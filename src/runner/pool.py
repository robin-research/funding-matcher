"""Container runner pool with autoscaling.

Manages a pool of long-lived Docker containers for sandboxed code execution.
Containers are kept warm (sleep infinity) and code is injected via docker exec.

Autoscaling behaviour:
- Maintains MIN_POOL_SIZE (= runner_pool_size) warm containers at all times.
- Scales up to MAX_POOL_SIZE (= runner_pool_max_size) when demand spikes.
- Scales back down to MIN_POOL_SIZE when containers are idle for IDLE_TIMEOUT seconds.
- Scale-up happens in a background daemon thread so acquire() is never blocked
  waiting for a brand-new container; instead it waits on the condition variable
  and is notified when the new container is ready.
"""

from __future__ import annotations

import logging
import subprocess
import threading
import time
from dataclasses import dataclass
from typing import Optional

logger = logging.getLogger(__name__)

_IDLE_CHECK_INTERVAL = 30.0  # seconds between idle-scaler sweeps


@dataclass
class Container:
    name: str
    id: str


class RunnerPool:
    """Thread-safe pool of sandboxed Docker containers with autoscaling."""

    def __init__(self) -> None:
        from src.config import get_settings

        self.settings = get_settings()

        try:
            import docker as docker_sdk  # noqa: F401
            self._docker_available = True
        except ImportError:
            self._docker_available = False
            logger.warning("Docker SDK not installed — RunnerPool disabled")
            return

        try:
            import docker as docker_sdk
            self._client = docker_sdk.from_env()
        except Exception as e:
            self._docker_available = False
            logger.warning("Docker daemon not reachable — RunnerPool disabled: %s", e)
            return

        # Pool sizing from settings
        self.MIN_POOL_SIZE: int = self.settings.runner_pool_size
        self.MAX_POOL_SIZE: int = self.settings.runner_pool_max_size
        self.IDLE_TIMEOUT: float = self.settings.runner_pool_idle_timeout
        self.ROTATE_EVERY: int = self.settings.runner_rotate_every
        self.POOL_ID: str = self.settings.runner_pool_id

        # State protected by _condition (which wraps an RLock)
        self._condition = threading.Condition(threading.RLock())
        self._free: list[Container] = []
        self._busy: set[str] = set()       # container names currently in use
        self._rotating: set[str] = set()   # names being rotated out
        self._run_counts: dict[str, int] = {}
        self._last_used: dict[str, float] = {}  # name → timestamp of last release
        self._scaling_up: int = 0           # number of in-flight scale-up threads
        self._initialized = False

        # Start idle-scaler daemon
        t = threading.Thread(target=self._idle_scaler_loop, daemon=True, name=f"idle-scaler-{self.POOL_ID}")
        t.start()

    # -------------------------------------------------------------------------
    # Helpers
    # -------------------------------------------------------------------------

    def _label_filter(self) -> dict:
        return {"label": f"cc.runner.pool={self.POOL_ID}"}

    @property
    def _total_managed(self) -> int:
        """Total containers under management (free + busy + rotating)."""
        return len(self._free) + len(self._busy) + len(self._rotating)

    # -------------------------------------------------------------------------
    # Startup
    # -------------------------------------------------------------------------

    def ensure_pool(self) -> None:
        """Bring the pool up to MIN_POOL_SIZE.

        Discovers existing containers (running or stopped), restarts stopped
        ones, and creates new containers to fill gaps.  Safe to call multiple
        times.
        """
        if not self._docker_available:
            raise RuntimeError("Docker SDK not installed")

        with self._condition:
            if self._initialized:
                return

        # Discover existing containers outside the lock (network I/O)
        try:
            existing_containers = self._client.containers.list(
                all=True, filters=self._label_filter()
            )
        except Exception as e:
            raise RuntimeError(f"Failed to list containers: {e}") from e

        # Resolve the current worker image so we can drop stale-image runners left
        # over from a previous deploy. Best-effort: None disables the check (we then
        # adopt as before rather than risk breaking startup).
        try:
            current_image_id = self._client.images.get(self.settings.worker_image_name).id
        except Exception as e:
            current_image_id = None
            logger.warning("Could not resolve image %s for staleness check: %s",
                           self.settings.worker_image_name, e)

        with self._condition:
            known_names = {c.name for c in self._free} | self._busy | self._rotating

            for c in existing_containers:
                if c.name in known_names:
                    continue
                # After a redeploy, runners from the previous image are still labelled
                # and would otherwise be adopted (and serve old code). Remove any whose
                # image differs from the current worker image. This is a no-op when the
                # image is unchanged, so a normal API restart still reuses the warm pool.
                if current_image_id is not None:
                    c_image_id = getattr(getattr(c, "image", None), "id", None)
                    if c_image_id is not None and c_image_id != current_image_id:
                        try:
                            c.remove(force=True)
                            logger.info("Removed stale-image runner %s (rebuilt image differs)", c.name)
                        except Exception as e:
                            logger.warning("Could not remove stale runner %s: %s", c.name, e)
                        continue
                if c.status != "running":
                    try:
                        c.start()
                        logger.info("Restarted stopped container %s", c.name)
                    except Exception as e:
                        logger.warning("Could not restart %s: %s", c.name, e)
                        continue
                container = Container(name=c.name, id=c.id)
                self._free.append(container)
                self._run_counts[c.name] = 0
                self._last_used[c.name] = time.time()
                known_names.add(c.name)

            # Count in-flight scale-ups to avoid over-provisioning
            already = self._total_managed + self._scaling_up
            needed = max(0, self.MIN_POOL_SIZE - already)

        # Create missing containers outside the lock, then add to free list
        for _ in range(needed):
            c = self._start_new_container()
            if c:
                with self._condition:
                    self._free.append(c)
                    self._last_used[c.name] = time.time()
                    self._condition.notify_all()

        with self._condition:
            self._initialized = True
            self._condition.notify_all()

        logger.info(
            "Pool %s ready: %d free, %d busy (min=%d, max=%d)",
            self.POOL_ID, len(self._free), len(self._busy),
            self.MIN_POOL_SIZE, self.MAX_POOL_SIZE,
        )

    # -------------------------------------------------------------------------
    # Acquire / Release
    # -------------------------------------------------------------------------

    def acquire(self, timeout: float = 10.0) -> Optional[Container]:
        """Borrow a container from the pool.

        If no free container is available and the pool is below MAX_POOL_SIZE,
        a scale-up is triggered in the background and this call waits up to
        *timeout* seconds for it to complete.

        Returns None on timeout.
        """
        if not self._docker_available:
            raise RuntimeError("Docker SDK not installed")

        deadline = time.monotonic() + timeout

        with self._condition:
            while True:
                # Pick a free container
                if self._free:
                    container = self._free.pop(0)
                    self._busy.add(container.name)
                    logger.debug("Acquired container %s (%d free remaining)", container.name, len(self._free))
                    return container

                # Can we scale up?
                total = self._total_managed + self._scaling_up
                if total < self.MAX_POOL_SIZE:
                    self._scaling_up += 1
                    t = threading.Thread(
                        target=self._scale_up_one,
                        daemon=True,
                        name=f"scale-up-{self.POOL_ID}",
                    )
                    t.start()

                # Wait for a container to become free
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    logger.warning(
                        "Pool %s: no container available within %.1fs timeout "
                        "(free=%d, busy=%d, rotating=%d, scaling_up=%d)",
                        self.POOL_ID, timeout,
                        len(self._free), len(self._busy),
                        len(self._rotating), self._scaling_up,
                    )
                    return None

                self._condition.wait(timeout=min(remaining, 1.0))

    def release(self, container: Container) -> None:
        """Return a container to the pool.

        If ROTATE_EVERY > 0 and the container has hit its run limit, it is
        replaced asynchronously while another warm container takes its slot.
        """
        if not self._docker_available:
            return

        with self._condition:
            self._busy.discard(container.name)
            run_count = self._run_counts.get(container.name, 0) + 1
            self._run_counts[container.name] = run_count

            should_rotate = self.ROTATE_EVERY > 0 and run_count >= self.ROTATE_EVERY
            if should_rotate:
                self._rotating.add(container.name)
                logger.debug("Rotating container %s after %d run(s)", container.name, run_count)
            else:
                self._free.append(container)
                self._last_used[container.name] = time.time()
                self._condition.notify_all()

        if should_rotate:
            t = threading.Thread(
                target=self._rotate_container,
                args=(container,),
                daemon=True,
                name=f"rotate-{container.name}",
            )
            t.start()

    # -------------------------------------------------------------------------
    # Scale-up
    # -------------------------------------------------------------------------

    def _scale_up_one(self) -> None:
        """Create one new container and add it to the free list."""
        try:
            container = self._start_new_container()
            if container:
                with self._condition:
                    self._free.append(container)
                    self._last_used[container.name] = time.time()
                    self._scaling_up = max(0, self._scaling_up - 1)
                    self._condition.notify_all()
                    logger.info(
                        "Scale-up: added container %s (pool %s: free=%d, busy=%d)",
                        container.name, self.POOL_ID, len(self._free), len(self._busy),
                    )
        except Exception as e:
            logger.error("Scale-up failed for pool %s: %s", self.POOL_ID, e)
            with self._condition:
                self._scaling_up = max(0, self._scaling_up - 1)
                self._condition.notify_all()

    def _start_new_container(self) -> Optional[Container]:
        """Spin up one container and return it (not yet in free list)."""
        ts = int(time.time() * 1000)
        with self._condition:
            idx = self._total_managed + self._scaling_up
        name = f"cc-runner-{self.POOL_ID}-{ts}-{idx}"

        try:
            c = self._client.containers.run(
                self.settings.worker_image_name,
                command=["sh", "-lc", "sleep infinity"],
                name=name,
                detach=True,
                stdin_open=True,
                labels={"cc.runner.pool": self.POOL_ID},
                network_mode="none",
                read_only=True,
                tmpfs={"/tmp": "size=64m"},
                cap_drop=["ALL"],
                security_opt=["no-new-privileges"],
                mem_limit="128m",
                nano_cpus=500_000_000,
            )
            logger.debug("Started container %s (id=%s)", name, c.id[:12])
            container = Container(name=name, id=c.id)
            with self._condition:
                self._run_counts[name] = 0
            return container
        except Exception as e:
            logger.error("Failed to start container %s: %s", name, e)
            return None

    # -------------------------------------------------------------------------
    # Rotation
    # -------------------------------------------------------------------------

    def _rotate_container(self, old: Container) -> None:
        """Remove an old container and replace it with a fresh one."""
        # Create replacement first so the pool size stays stable
        new = self._start_new_container()

        with self._condition:
            self._rotating.discard(old.name)
            if new:
                self._free.append(new)
                self._last_used[new.name] = time.time()
                self._condition.notify_all()

        self._remove_container(old)

        if new:
            logger.debug("Rotated %s → %s", old.name, new.name)

    # -------------------------------------------------------------------------
    # Idle scaler (scale-down)
    # -------------------------------------------------------------------------

    def _idle_scaler_loop(self) -> None:
        while True:
            time.sleep(_IDLE_CHECK_INTERVAL)
            try:
                self._maybe_scale_down()
            except Exception as e:
                logger.warning("Idle scaler error (pool %s): %s", self.POOL_ID, e)

    def _maybe_scale_down(self) -> None:
        now = time.time()
        to_remove: list[Container] = []

        with self._condition:
            current_total = len(self._free) + len(self._busy) + len(self._rotating)
            if current_total <= self.MIN_POOL_SIZE:
                return

            # Candidates: free containers that have been idle long enough
            # Keep at least MIN_POOL_SIZE containers total
            removable_slots = current_total - self.MIN_POOL_SIZE
            remaining_free = list(self._free)
            new_free = []

            for c in remaining_free:
                if removable_slots <= 0:
                    new_free.append(c)
                    continue
                idle_for = now - self._last_used.get(c.name, now)
                if idle_for >= self.IDLE_TIMEOUT:
                    to_remove.append(c)
                    removable_slots -= 1
                else:
                    new_free.append(c)

            self._free = new_free

        for c in to_remove:
            logger.info(
                "Scale-down: removing idle container %s (pool %s, idle for %.0fs)",
                c.name, self.POOL_ID,
                now - self._last_used.get(c.name, now),
            )
            self._remove_container(c)
            with self._condition:
                self._run_counts.pop(c.name, None)
                self._last_used.pop(c.name, None)

    # -------------------------------------------------------------------------
    # Cleanup helpers
    # -------------------------------------------------------------------------

    def _remove_container(self, container: Container) -> None:
        try:
            c = self._client.containers.get(container.name)
            c.remove(force=True)
            logger.debug("Removed container %s", container.name)
        except Exception as e:
            logger.warning("Could not remove container %s: %s", container.name, e)

    def cleanup(self) -> None:
        """Remove all containers managed by this pool."""
        if not self._docker_available:
            return
        try:
            containers = self._client.containers.list(
                all=True, filters=self._label_filter()
            )
            for c in containers:
                try:
                    c.remove(force=True)
                    logger.debug("Cleanup: removed %s", c.name)
                except Exception as e:
                    logger.warning("Cleanup: could not remove %s: %s", c.name, e)
        except Exception as e:
            logger.warning("Cleanup failed for pool %s: %s", self.POOL_ID, e)


# ---------------------------------------------------------------------------
# Module-level singleton and exec helper
# ---------------------------------------------------------------------------

_pool: Optional[RunnerPool] = None
_pool_lock = threading.Lock()


def get_pool() -> RunnerPool:
    """Return (or lazily create) the process-level RunnerPool singleton."""
    global _pool
    if _pool is None:
        with _pool_lock:
            if _pool is None:
                _pool = RunnerPool()
                if not _pool._docker_available:
                    raise RuntimeError("Docker SDK not installed")
    return _pool


def exec_in_container(
    container_name: str,
    payload: str,
    timeout: float,
) -> subprocess.CompletedProcess:
    """Execute the runtime worker inside *container_name* with *payload* on stdin.

    Uses the Docker CLI (subprocess) rather than the SDK exec API so that we
    can stream stdin reliably and capture stdout/stderr as strings.
    """
    result = subprocess.run(
        [
            "docker", "exec", "-i", container_name,
            "python", "-u", "-m", "runtime_worker.main",
        ],
        input=payload,
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    return result
