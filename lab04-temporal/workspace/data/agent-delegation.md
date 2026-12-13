# Agents: delegation

Delegation passes a subtask to a subagent with a separate context and budget.

## Overview

Delegation lets the main agent avoid inflating its own context: a complex subtask goes to a
nested agent that returns a condensed result.

## Details

FACT-CONTROL: delegating to a subagent keeps a separate context and budget.

The subagent receives a natural-language task, plans the steps itself and returns the
result. The parent sees only the result, not the whole reasoning trace.

## Limitations

Delegation adds latency and a risk of losing details during compression. An explicit budget
limit is needed, otherwise nested agents will exhaust the shared budget.
