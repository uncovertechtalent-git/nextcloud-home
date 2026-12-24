"""A small stateful fake of the Deck API (Nextcloud Deck 1.19), for the tests of ncctl deck and beads-board.py.

It answers the calls these scripts make, the way Deck does where it matters:
- a card listed under /stacks is never archived; archived cards come from /stacks/archived;
- PUT on a card takes the stack from the URL, and that may be a stack of another board (a move between
  boards keeps the card id, and so its comments; labels go across by title, as CardService::update does);
- reorder puts the card on the stack named in the URL;
- comments live on the card id, newest first, at most 200 per page, in the OCS envelope;
- comment search is the unified search provider search-deck-comment;
- the archived listing is not enriched: commentsCount 0 and dependentCards null, as StackService::findAllArchived;
  a single card read (GET .../cards/ID) is enriched.
Every request is logged as (method, path). Nothing here talks to a network but the local test server.
"""
import json
import re
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, HTTPServer

D = "/index.php/apps/deck/api/v1.0"
O = "/ocs/v2.php/apps/deck/api/v1.0"


class State:
    def __init__(self):
        self.boards = {}      # id -> {"title", "color", "archived", "acl": [(type, name)], "labels": {id: title}}
        self.stacks = {}      # id -> {"board", "title", "order"}
        self.cards = {}       # id -> {"id", "title", "description", "stack", "archived", "order", "owner", "labels": [id], "done"}
        self.comments = {}    # card id -> [{"id", "message", "actorId", "creationDateTime"}]
        self.log = []
        self.update_without_labels = False
        self.links_not_stored = False   # Deck answers a link POST without storing it
        self.links_refused = set()      # card ids whose link calls get 403
        self.next = {"board": 4, "stack": 10, "card": 1000, "label": 100, "comment": 400}

    def new(self, kind):
        self.next[kind] += 1
        return self.next[kind]

    # helpers for tests
    def add_board(self, title, acl=(), bid=None, owner="agent", deleted=False):
        bid = bid or self.new("board")
        self.boards[bid] = {"title": title, "color": "0082c9", "archived": False, "acl": list(acl), "labels": {},
                            "owner": owner, "deletedAt": 1 if deleted else 0}
        return bid

    def add_stack(self, bid, title, order=0):
        sid = self.new("stack")
        self.stacks[sid] = {"board": bid, "title": title, "order": order}
        return sid

    def add_card(self, sid, title, description="", owner="agent", archived=False, cid=None):
        cid = cid or self.new("card")
        self.cards[cid] = {"id": cid, "title": title, "description": description, "stack": sid, "archived": archived,
                           "order": 0, "owner": owner, "labels": [], "done": None, "deps": []}
        return cid

    def add_comment(self, cid, message, actor="agent"):
        mid = self.new("comment")
        self.comments.setdefault(cid, []).append({"id": mid, "objectId": cid, "message": message, "actorId": actor,
                                                  "actorType": "users", "creationDateTime": "2026-12-21T12:%02d:00+00:00" % (mid % 60)})
        return mid

    def board_of(self, cid):
        return self.stacks[self.cards[cid]["stack"]]["board"]

    def board_id(self, title):
        return next(b for b, v in self.boards.items() if v["title"] == title)

    def cards_on(self, title, archived=False):
        bid = self.board_id(title)
        return {c["id"]: c for c in self.cards.values() if self.stacks[c["stack"]]["board"] == bid and c["archived"] == archived}

    def stack_title(self, cid):
        return self.stacks[self.cards[cid]["stack"]]["title"]

    def label_titles(self, cid):
        bid = self.board_of(cid)
        return sorted(self.boards[bid]["labels"][l] for l in self.cards[cid]["labels"])

    def writes(self):
        return [x for x in self.log if x[0] != "GET"]

    # JSON as Deck sends it
    def card_json(self, c):
        bid = self.stacks[c["stack"]]["board"]
        return {"id": c["id"], "title": c["title"], "description": c["description"], "stackId": c["stack"], "archived": c["archived"],
                "order": c["order"], "owner": {"uid": c["owner"]}, "duedate": None, "done": c["done"],
                "labels": [{"id": l, "title": self.boards[bid]["labels"][l]} for l in c["labels"]],
                "commentsCount": len(self.comments.get(c["id"], [])), "dependentCards": list(c.get("deps", []))}

    def stacks_json(self, bid, archived):
        out = []
        for sid, s in sorted(self.stacks.items(), key=lambda kv: (kv[1]["order"], kv[0])):
            if s["board"] != bid:
                continue
            cards = [self.card_json(c) for c in self.cards.values() if c["stack"] == sid and c["archived"] == archived]
            if archived:  # as Deck 1.19.3: the archived listing is not enriched (no counts, no dependencies)
                cards = [dict(c, commentsCount=0, dependentCards=None) for c in cards]
            if archived and not cards:
                continue
            out.append({"id": sid, "title": s["title"], "boardId": bid, "order": s["order"], "cards": cards})
        return out


class Handler(BaseHTTPRequestHandler):
    st = None

    def log_message(self, *a):
        pass

    def _send(self, obj, code=200):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _ocs(self, data, code=200):
        return self._send({"ocs": {"meta": {"status": "ok", "statuscode": code}, "data": data}}, code)

    def _handle(self):
        st, m = Handler.st, self.command
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n)) if n else {}
        url = urllib.parse.urlparse(self.path)
        p, q = url.path, dict(urllib.parse.parse_qsl(url.query))
        st.log.append((m, self.path))
        if p == D + "/boards":
            if m == "GET":
                return self._send([{"id": b, "title": v["title"], "archived": v["archived"], "deletedAt": v["deletedAt"],
                                    "owner": {"uid": v["owner"]}} for b, v in sorted(st.boards.items())])
            return self._send({"id": st.add_board(body["title"])})
        mb = re.fullmatch(D + r"/boards/(\d+)(/.*)?", p)
        if mb:
            bid, rest = int(mb.group(1)), mb.group(2) or ""
            if bid not in st.boards:
                return self._send({"message": "no board"}, 404)
            b = st.boards[bid]
            if rest == "" and m == "GET":
                return self._send({"id": bid, "title": b["title"], "owner": {"uid": b["owner"]}, "labels": [{"id": i, "title": t} for i, t in b["labels"].items()],
                                   "acl": [{"type": t, "participant": {"type": t, "primaryKey": n_}} for t, n_ in b["acl"]]})
            if rest == "" and m == "PUT":
                b["title"], b["color"], b["archived"] = body["title"], body["color"], body.get("archived", False)
                return self._send({"id": bid, "title": b["title"]})
            if rest == "/labels":
                lid = st.new("label")
                b["labels"][lid] = body["title"]
                return self._send({"id": lid})
            if rest == "/acl":
                b["acl"].append((body["type"], body["participant"]))
                return self._send({"id": 1})
            if rest == "/stacks":
                if m == "GET":
                    return self._send(st.stacks_json(bid, False))
                return self._send({"id": st.add_stack(bid, body["title"], body.get("order", 0))})
            if rest == "/stacks/archived":
                return self._send(st.stacks_json(bid, True))
            mc = re.fullmatch(r"/stacks/(\d+)/cards(?:/(\d+))?(?:/(\w+))?", rest)
            if mc:
                sid, cid, verb = int(mc.group(1)), mc.group(2) and int(mc.group(2)), mc.group(3)
                if sid not in st.stacks or st.stacks[sid]["board"] != bid:
                    return self._send({"message": "stack not on this board"}, 400)
                if cid is None and m == "POST":
                    cid = st.add_card(sid, body["title"], body.get("description", ""))
                    st.cards[cid]["order"] = body.get("order", 0)
                    return self._send(st.card_json(st.cards[cid]))
                card = st.cards.get(cid)
                if card is None:
                    return self._send({"message": "no card"}, 404)
                if verb is None and m == "GET":
                    return self._send(st.card_json(card))
                if m == "DELETE":
                    del st.cards[cid]
                    return self._send({})
                if verb == "reorder":
                    card["stack"], card["order"] = sid, body.get("order", 0)
                    return self._send([st.card_json(c) for c in st.cards.values() if c["stack"] == sid])
                if verb == "archive":
                    card["archived"] = True
                    return self._send(st.card_json(card))
                if verb == "unarchive":
                    card["archived"] = False
                    return self._send(st.card_json(card))
                if verb in ("assignLabel", "removeLabel"):
                    if body["labelId"] not in st.boards[st.board_of(cid)]["labels"]:
                        return self._send({"message": "label of another board"}, 400)
                    (card["labels"].append if verb == "assignLabel" else card["labels"].remove)(body["labelId"])
                    return self._send(st.card_json(card))
                if verb is None and m == "PUT":
                    assert body["type"] == "plain" and isinstance(body["owner"], str), body
                    old_board = st.board_of(cid)
                    card.update(title=body["title"], description=body["description"], stack=sid, order=body.get("order", 0),
                                done=body.get("done"))
                    if bid != old_board:  # labels follow by title, made on the new board when missing
                        titles = [st.boards[old_board]["labels"][l] for l in card["labels"]]
                        card["labels"] = []
                        for t in titles:
                            lid = next((i for i, x in b["labels"].items() if x == t), None) or st.new("label")
                            b["labels"][lid] = t
                            card["labels"].append(lid)
                    out = st.card_json(card)
                    if st.update_without_labels:  # to test a client that must not rely on labels in the answer
                        out.pop("labels")
                    return self._send(out)
            return self._send({"message": "not here"}, 404)
        md = re.fullmatch(O + r"/cards/(\d+)/dependentCards/(\d+)", p)
        if md:  # as CardService: edit right on the waiting card, which must not be archived; the other card must exist
            cid, dep = int(md.group(1)), int(md.group(2))
            if cid not in st.cards or dep not in st.cards:
                return self._ocs({"message": "no card"}, 404)
            if st.cards[cid]["archived"]:
                return self._ocs({"message": "Operation not allowed. This card is archived."}, 400)
            if cid in st.links_refused or dep in st.links_refused:
                return self._ocs({"message": "Permission denied"}, 403)
            deps = st.cards[cid].setdefault("deps", [])
            if m == "POST" and st.links_not_stored:
                pass
            elif m == "POST" and dep not in deps:
                deps.append(dep)
            elif m == "DELETE" and dep in deps:
                deps.remove(dep)
            return self._ocs(st.card_json(st.cards[cid]))
        mo = re.fullmatch(O + r"/cards/(\d+)/comments(?:/(\d+))?", p)
        if mo:
            cid = int(mo.group(1))
            if cid not in st.cards:
                return self._ocs({"message": "no card"}, 404)
            if mo.group(2) or m not in ("GET", "POST"):
                raise AssertionError("a comment was changed or deleted: %s %s" % (m, self.path))
            if m == "POST":
                if len(body["message"]) > 1000:
                    return self._ocs({"message": "too long"}, 400)
                mid = st.add_comment(cid, body["message"])
                return self._ocs(next(c for c in st.comments[cid] if c["id"] == mid))
            limit, offset = min(int(q.get("limit", 20)), 200), int(q.get("offset", 0))
            newest = sorted(st.comments.get(cid, []), key=lambda c: -c["id"])
            return self._ocs(newest[offset:offset + limit])
        if p == "/ocs/v2.php/search/providers/search-deck-comment/search":
            term = q.get("term", "").lower()
            hits = [(cid, c) for cid, cs in st.comments.items() for c in cs if term in c["message"].lower()]
            hits.sort(key=lambda h: -h[1]["id"])
            return self._ocs({"name": "Card comments", "isPaginated": True, "cursor": None, "entries": [
                {"title": "%s on %s" % (c["actorId"], st.cards[cid]["title"]), "subline": c["message"],
                 "resourceUrl": "http://nc/index.php/apps/deck/#/board/%d/card/%d/comments/%d" % (st.board_of(cid), cid, c["id"])}
                for cid, c in hits[:int(q.get("limit", 20))]]})
        if p == O + "/search":
            term = q.get("term", "").lower()
            out = []
            for c in st.cards.values():
                if term in c["title"].lower() or term in c["description"].lower():
                    bid = st.board_of(c["id"])
                    out.append(dict(st.card_json(c), relatedBoard={"id": bid, "title": st.boards[bid]["title"]},
                                    relatedStack={"id": c["stack"], "title": st.stack_title(c["id"])}))
            return self._ocs(out)
        return self._send({"message": "unknown"}, 404)

    do_GET = do_POST = do_PUT = do_DELETE = _handle


def serve():
    """Start the fake on a free port. Returns (server, port); set Handler.st to a State before each test."""
    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, server.server_port
