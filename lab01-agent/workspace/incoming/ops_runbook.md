# Operations runbook

Cluster health check: GET _cluster/health, the status must be green or yellow.
Node restart: stop, wait for shard reallocation, start.

Monitoring: watch the number of pending tasks and unassigned shards.
