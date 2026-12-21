"""Funding-program ingestion: the scraper front-end for ``funding_programs``.

* ``worker`` — claims ``scrape_jobs``, runs the scraper agent, writes results to the
  ``scraped_programs`` staging table.
* ``repo`` — staging/promotion data access used by the ``/ingest`` API router.
"""
