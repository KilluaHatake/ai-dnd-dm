"""REST surface (V5/M4): campaign lifecycle for the lobby entry path.

``POST /api/campaigns`` (create — room code + host token),
``POST /api/campaigns/{room_code}/join`` (player join token, OQ2),
``GET  /api/campaigns/{room_code}/bootstrap`` (player-safe initial state).

The WS hub (``app/ws/hub.py``) consumes the same join-token store and the same
snapshot whitelist path — REST never duplicates a second state-serialization
route (R3 stays structural: one builder, one filter).
"""
