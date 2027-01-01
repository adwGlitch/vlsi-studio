# workers/cloud-worker

Celery-based cloud execution worker for VLSI Studio M1. Consumes `vlsi.jobs.execute_reference` and `vlsi.jobs.recover_stale` tasks from Redis and executes only allowlisted reference tasks.
