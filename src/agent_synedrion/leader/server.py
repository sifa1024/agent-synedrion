"""The leader is itself an A2A server.

The CLI (and later the web UI, or any other A2A client) talks to it over A2A.
Binds 127.0.0.1, requires the shared bearer token, and streams progress as task status
updates carrying agent_synedrion.* metadata (agent id, subtask id, cost so far).
Single owner: only the leader writes task state; clients only read and send.
"""
