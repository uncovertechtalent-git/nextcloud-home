#!/usr/bin/env python3
"""Create or complete the shared Talk room for the house. Safe to run again.

Runs as the agent user through ncctl (same folder), on the machine that hosts
the stack. It looks the room up by name among the agent's rooms and only adds
what is missing: the room, and the invitation of each group named below. It
never removes a member or a room and never posts a message.

  scripts/house-room.py            apply
  scripts/house-room.py --dry-run  print what it would add

Change ROOM or GROUPS and run it again.
"""
import importlib.machinery
import importlib.util
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
_loader = importlib.machinery.SourceFileLoader("ncctl", os.path.join(HERE, "ncctl"))
_spec = importlib.util.spec_from_loader("ncctl", _loader)
ncctl = importlib.util.module_from_spec(_spec)
_loader.exec_module(ncctl)

ROOM = "House"
GROUPS = ["house", "admin"]
ROOMS = "/ocs/v2.php/apps/spreed/api/v4/room?format=json"
ROOM_PATH = "/ocs/v2.php/apps/spreed/api/v4/room/%s/participants?format=json"


def plan_and_apply(dry):
    actions = []
    rooms = [r for r in ncctl.ocs_data(ncctl.api("GET", ROOMS)) if (r.get("displayName") or r.get("name")) == ROOM and r.get("type") == 2]
    if len(rooms) > 1:
        raise ncctl.Fail("more than one group room called %r; remove or rename the extras first" % ROOM)
    if rooms:
        token = rooms[0]["token"]
    else:
        actions.append("create room %s" % ROOM)
        token = None if dry else ncctl.ocs_data(ncctl.api("POST", ROOMS, {"roomType": 2, "roomName": ROOM}))["token"]
    members = ncctl.ocs_data(ncctl.api("GET", ROOM_PATH % token)) if token else []
    have = {(p.get("actorType"), p.get("actorId")) for p in members}
    for g in GROUPS:
        if ("groups", g) not in have:
            actions.append("invite group %s" % g)
            if not dry:
                ncctl.api("POST", ROOM_PATH % token, {"newParticipant": g, "source": "groups"})
    return token, actions


def main(argv):
    dry = "--dry-run" in argv
    try:
        token, actions = plan_and_apply(dry)
    except ncctl.Fail as e:
        print("house-room: %s" % e, file=sys.stderr)
        return e.code
    for a in actions:
        print(("would " if dry else "did ") + a)
    if not actions:
        print("nothing to do, the room is complete")
    if token:
        print("room token %s" % token)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
