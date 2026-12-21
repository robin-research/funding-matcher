import concurrent.futures
import json
import logging
import os
import sys
import types
from typing import Any, Dict, List, Tuple, Optional

from models.eligibility import EligibilityStatus, EligibilityResult
from models.project import Project


LOG = logging.getLogger(__name__)


def _basic_logging(level: str) -> None:
	level_map = {
		"DEBUG": logging.DEBUG,
		"INFO": logging.INFO,
		"WARNING": logging.WARNING,
		"ERROR": logging.ERROR,
		"CRITICAL": logging.CRITICAL,
	}
	logging.basicConfig(
		level=level_map.get(level.upper(), logging.INFO),
		format="%(asctime)s - %(levelname)s - %(message)s",
		stream=sys.stderr,
	)


"""
Trust model: The DB-hosted code is pre-linted and AST-validated upstream, so we don't restrict builtins here.
We still keep robust try/except around exec and invocation to surface runtime errors cleanly.
The runner does not access databases or the network; it receives code inline with IDs.
"""


## No DB/network access here by design.


def _load_config(path: str = os.path.join(os.path.dirname(__file__), "config.yaml")) -> Dict[str, Any]:
	"""Tiny YAML (flat) parser to avoid adding dependencies. Supports key: value lines only."""
	cfg: Dict[str, Any] = {}
	try:
		with open(path, "r", encoding="utf-8") as f:
			for raw_line in f:
				line = raw_line.strip()
				if not line or line.startswith("#"):
					continue
				if ":" not in line:
					continue
				k, v = line.split(":", 1)
				k = k.strip()
				v = v.strip()
				# Remove inline comments
				if "#" in v:
					v = v.split("#", 1)[0].strip()
				if v.lower() in {"null", "none", ""}:
					cfg[k] = None
				elif v.lower() in {"true", "false"}:
					cfg[k] = v.lower() == "true"
				else:
					# Try int, then float, else keep string
					try:
						cfg[k] = int(v)
					except ValueError:
						try:
							cfg[k] = float(v)
						except ValueError:
							cfg[k] = v
	except FileNotFoundError:
		pass
	return cfg


def _exec_code(code_text: str) -> types.ModuleType:
	"""Compile and exec user code into an isolated module-like namespace."""
	module = types.ModuleType("user_check")
	# Allow standard builtins (including import) based on upstream validation guarantees.
	namespace: Dict[str, Any] = {
		"__builtins__": __builtins__,
		"EligibilityStatus": EligibilityStatus,
		"EligibilityResult": EligibilityResult,
		"Project": Project,
	}
	compiled = compile(code_text, "<db-code>", "exec")
	# CRITICAL: Use single namespace so imports are visible to functions
	# When exec(code, globals, locals) uses two dicts, imports go into locals
	# but functions look for names in globals, causing NameError
	exec(compiled, namespace)  # noqa: S102 - controlled env
	module.__dict__.update(namespace)
	return module


def _coerce_result(res: Any) -> Optional[EligibilityResult]:
	"""Interpret `res` as an EligibilityResult, or return None if it isn't one.

	Generated code routinely returns its *own* EligibilityResult class — a different
	class object even when named identically — so ``isinstance`` is too narrow. And
	``model_validate(res, from_attributes=True)`` refuses to read attributes off an
	object whose class is *named* like the model (``model_attributes_type`` error). So
	we copy the model's own fields off ``res`` into a plain dict and validate that:
	Pydantic stays the source of truth (it coerces a ``status`` string into the enum and
	fills defaults), the field set is derived from the model (no hand-maintained list),
	and validating a dict avoids the name-collision guard.
	"""
	if isinstance(res, EligibilityResult):
		return res
	if res is None:
		return None
	is_dict = isinstance(res, dict)
	data: Dict[str, Any] = {}
	for f in EligibilityResult.model_fields:
		if (f in res) if is_dict else hasattr(res, f):
			data[f] = res[f] if is_dict else getattr(res, f)
	# Normalize status to its plain value (handles canonical/foreign enums and strings).
	if "status" in data:
		data["status"] = getattr(data["status"], "value", data["status"])
	try:
		return EligibilityResult.model_validate(data)
	except Exception:  # noqa: BLE001 - not result-shaped → treated as wrong type
		return None


def _run_one(code_text: str, project: Project) -> Dict[str, Any]:
	"""Execute one eligibility function and normalize its structured output.

	Contract: check_eligibility must return an EligibilityResult.

	Returns dict with keys: status, error, violations, successes,
	missing_fields, unmodeled_requirements
	"""
	base = {
		"status": "",
		"error": "",
		"violations": [],
		"successes": [],
		"missing_fields": [],
		"unmodeled_requirements": [],
	}
	try:
		if not code_text or not code_text.strip():
			base["error"] = "Empty code"
			return base
		mod = _exec_code(code_text)
		func = getattr(mod, "check_eligibility", None)
		if not callable(func):
			base["error"] = "Missing function 'check_eligibility(project: Project) -> EligibilityResult'"
			return base
		res = func(project)
		result = _coerce_result(res)
		if result is not None:
			base.update({
				"status": result.status.value,
				"violations": list(result.violations),
				"successes": list(result.successes),
				"missing_fields": list(result.missing_fields),
				"unmodeled_requirements": list(result.unmodeled_requirements),
			})
			return base
		# Not interpretable as an EligibilityResult — error per the contract. Rich
		# detail (module + status + attrs) so a recurrence is diagnosable; the new
		# wording also signals whether this code is the live one.
		attrs = [a for a in dir(res) if not a.startswith("_")][:12]
		base["error"] = (
			f"Return not result-shaped: {type(res).__module__}.{type(res).__name__}; "
			f"status={getattr(res, 'status', None)!r}; attrs={attrs}"
		)
		return base
	except Exception as e:  # noqa: BLE001 - return error up
		base["error"] = f"{e.__class__.__name__}: {e}"
		return base


## Code is provided inline; no fetch function needed.


def _run_batch(batch: List[Tuple[str, str]], project: Project) -> List[Dict[str, Any]]:
	"""Run a batch of (id, code) sequentially inside a single worker process."""
	out: List[Dict[str, Any]] = []
	for _id, code_text in batch:
		res = _run_one(code_text, project)
		res["id"] = _id
		out.append(res)
	return out


def _chunk(items: List[Tuple[str, str]], size: int) -> List[List[Tuple[str, str]]]:
	return [items[i : i + size] for i in range(0, len(items), size)]


def main() -> None:
	"""Entry point: load config, parse stdin payload, execute eligibility code blocks."""
	cfg = _load_config()
	_basic_logging(str(cfg.get("log_level", "INFO")))

	raw = sys.stdin.read()
	if not raw:
		print("[]")
		return
	try:
		payload = json.loads(raw)
	except Exception:
		LOG.error("Invalid JSON input")
		print("[]")
		return

	try:
		project = Project.model_validate(payload.get("project"))
		programs = payload.get("programs")
		if programs is None:
			ids: List[str] = list(payload.get("ids") or [])
			code_by_id: Dict[str, str] = dict(payload.get("code_by_id") or {})
			programs = [{"id": i, "code": code_by_id.get(i, "")} for i in ids]
	except Exception as e:  # noqa: BLE001
		LOG.error("Invalid payload: %s", e)
		print("[]")
		return

	if not programs:
		print("[]")
		return

	to_run: List[Tuple[str, str]] = [(str(p.get("id")), str(p.get("code") or "")) for p in programs]

	mode = str(cfg.get("mode", "auto")).lower()
	auto_min = int(cfg.get("auto_parallel_min", 20) or 20)
	batch_size = int(cfg.get("parallel_batch_size", 100) or 100)
	check_timeout = float(cfg.get("check_timeout_seconds", 10) or 10)
	max_workers_cfg: Optional[int] = None
	try:
		mw = cfg.get("parallel_max_workers")
		if mw not in (None, "", "null"):
			max_workers_cfg = int(mw)  # type: ignore[arg-type]
	except Exception:
		max_workers_cfg = None

	# Supported modes: sequential | parallel_batch | auto
	if mode not in {"sequential", "parallel_batch", "auto"}:
		mode = "auto"
	if mode == "auto":
		mode = "parallel_batch" if len(to_run) >= auto_min else "sequential"

	results: List[Dict[str, Any]] = []
	if mode == "sequential":
		for _id, code_text in to_run:
			res = _run_one(code_text, project)
			res["id"] = _id
			results.append(res)
	else:  # parallel_batch
		batches = _chunk(to_run, max(1, batch_size))
		max_workers = min(
			len(batches),
			max_workers_cfg if max_workers_cfg is not None else max(1, (os.cpu_count() or 1)),
		)

		with concurrent.futures.ProcessPoolExecutor(max_workers=max_workers) as pool:
			future_map = {pool.submit(_run_batch, b, project): idx for idx, b in enumerate(batches)}
			# Coarse timeout: per batch; scale by 1 (caller should tune batch_size)
			batch_timeout = check_timeout
			for fut in concurrent.futures.as_completed(future_map):
				idx = future_map[fut]
				try:
					batch_results = fut.result(timeout=batch_timeout)
					results.extend(batch_results)
				except concurrent.futures.TimeoutError:
					results.append({
						"id": f"batch-{idx}",
						"status": "",
						"error": "BatchTimeout",
						"violations": [],
						"successes": [],
						"missing_fields": [],
						"unmodeled_requirements": [],
					})
				except Exception as e:  # noqa: BLE001
					results.append({
						"id": f"batch-{idx}",
						"status": "",
						"error": f"{e.__class__.__name__}: {e}",
						"violations": [],
						"successes": [],
						"missing_fields": [],
						"unmodeled_requirements": [],
					})

	print(json.dumps(results))


if __name__ == "__main__":
	main()

