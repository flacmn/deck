# fake_phone.py

Plays the phone's part in room tuning against a service started with `python -m piplayer.room.service --simulated`:
finds it over Bonjour (or `--address HOST:PORT`), pairs with `--code`, measures the positions in the simulated room,
prints the proposed cuts and applies them. See the README, "Room tuning".
