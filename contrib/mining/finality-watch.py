#!/usr/bin/env python3
# Copyright (c) 2026 The BTX developers
# Distributed under the MIT software license, see the accompanying
# file COPYING or https://opensource.org/license/mit/.
"""Watch one BTX node and say when it has stopped following the network.

Read-only: it calls getfinalityinfo, getblockchaininfo, getchaintips,
getblockheader, getpeerinfo, getreorgrecoverystatus and uptime through btx-cli
and never changes the node. Standard library only. POSIX.

What it reports:
  1. A parked branch whose stored blocks have more chainwork than the active
     tip (the node refused a deep reorganization and the refused branch is the
     heavier one).
  2. What the node itself says in getblockchaininfo: is_stale,
     competing_heavier_header, better_work_twin_blocked_by_local_commitment.
  3. A tip that has not moved while headers, or peers, are ahead.
  4. The warning codes of getfinalityinfo.

Examples:
  finality-watch.py --once             one pass; exit 0 OK, 1 WARN, 2 ALERT, 3 node not reachable or wrong usage
  finality-watch.py --interval 60      loop; one summary line per pass, the reasons below it
  finality-watch.py --cli "btx-cli -datadir=/srv/btx" --exec /usr/local/bin/notify.sh

--exec runs your command when the level changes (also at the start if it is
not OK). It gets BTX_WATCH_LEVEL and BTX_WATCH_SUMMARY in the environment and
the full report on standard input. Use it to send yourself a message.

This script only tells you. It never runs reconsiderblock or invalidateblock,
and it cannot tell an honest heavier branch from a hostile one: check the block
hash at the fork height with two independent sources before you act.

When a rule waits before it says ALERT: a node can leave a parked branch by
itself (the deep-fork resolver, or -reorgpolicy=bounded after its stall time).
Rule 1 says ALERT at once only when the active tip has an attestation quorum
and the reorg policy is not bounded, because the resolver does not act then.
In every other case it says WARN until --parked-minutes have passed.

Limit: rules 1, 2 and 4 rest on what this node knows about itself. The peer
rule (3) is the only check here that looks outside the node. OK means that this
node shows none of the signs above. It does not mean that the network agrees
with this node.
"""
import argparse
import json
import os
import shlex
import subprocess
import sys
import time

LEVELS = ["OK", "WARN", "ALERT"]
# getfinalityinfo warning codes (src/rpc/matmul_trusted.cpp).
# SETUP codes describe how the node is configured. They do not change from pass
# to pass, so they are shown as notes unless --setup-warnings is given.
# Every other code describes what the node sees right now: WARN.
SETUP_CODES = {"single_key_trusted_authority", "collocated_signer_pin", "deep_reorg_parking_disabled",
               "open_attestors_enabled", "no_spare_pin_member", "not_a_chain_oracle"}
WALK_BACK = 12  # how far to look below a parked tip for a block whose body is stored


class NodeError(Exception):
    pass


def rpc(cli, *args):
    try:
        p = subprocess.run([*cli, *[str(a) for a in args]], capture_output=True, text=True, encoding="utf8", timeout=120)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise NodeError("%s: %s" % (args[0], e))
    if p.returncode != 0:
        raise NodeError("%s: %s" % (args[0], " ".join((p.stderr or p.stdout).split())[:300]))
    out = p.stdout.strip()
    try:
        return json.loads(out)
    except ValueError:
        return out


def has_body(header):
    """getblockheader names nTx only when this node has the block body."""
    try:
        return int(header.get("nTx") or 0) > 0
    except (AttributeError, TypeError, ValueError):
        return False


def stored_head(cli, block_hash):
    """Walk back from a branch tip to the newest block whose body is stored. None if there is none near the tip."""
    for _ in range(WALK_BACK):
        header = rpc(cli, "getblockheader", block_hash)
        if has_body(header):
            return header
        block_hash = header.get("previousblockhash")
        if not block_hash:
            break
    return None


def one_pass(cli, st, o, now):
    """Return (level, summary, lines). st carries what the last passes saw."""
    fi = rpc(cli, "getfinalityinfo")
    bi = rpc(cli, "getblockchaininfo")
    tip = fi.get("active_tip") or {}
    height, tip_hash = tip.get("height", bi.get("blocks")), tip.get("hash", bi.get("bestblockhash"))
    headers = bi.get("headers", height)
    ibd = bool(bi.get("initialblockdownload"))
    if st.get("tip") != tip_hash:
        st["tip"], st["tip_since"] = tip_hash, now
    still = now - st.get("tip_since", now)
    try:
        # A node that was restarted has not stalled for longer than it has run.
        still = min(still, max(0, int(rpc(cli, "uptime"))))
    except (NodeError, TypeError, ValueError):
        pass
    policy = None
    try:
        policy = rpc(cli, "getreorgrecoverystatus").get("mode")
    except (NodeError, AttributeError):
        pass
    found = []  # (level, code, text)

    parked = fi.get("parked_branches") or []
    tip_work = int(tip.get("chainwork", "0") or "0", 16)
    quorum = bool(tip.get("has_quorum"))
    tips = None
    seen_roots = set()
    unread = 0
    for b in parked:
        root = b.get("root", "?")
        seen_roots.add(root)
        if not b.get("tip"):
            unread += 1
            continue  # the RPC names a tip for a root only when it knows one
        if tips is None:
            try:
                tips = {t["hash"]: t for t in rpc(cli, "getchaintips")}
            except (NodeError, KeyError, TypeError):
                tips = {}
        status = (tips.get(b["tip"]) or {}).get("status", "unknown")
        if status == "invalid":
            found.append((0, "parked_branch_invalid", "parked branch with root %s is marked invalid on this node" % root))
            continue
        head = None
        try:
            head = stored_head(cli, b["tip"])
            heavier = head is not None and int(head["chainwork"], 16) > tip_work
        except (NodeError, AttributeError, KeyError, ValueError, TypeError):
            heavier = None
        if heavier is False:
            continue
        first = st.setdefault("parked_since", {}).setdefault(root, now)
        mins = (now - first) / 60.0
        depth = b.get("depth")
        if heavier is None:
            found.append((1, "parked_branch_unread", "parked branch with root %s (branch tip %s at height %s): its chainwork could not be read"
                          % (root, b["tip"], b.get("tip_height"))))
            continue
        text = ("parked branch has more chainwork than the active tip: root %s, newest stored block %s at height %s (%+d against this node), "
                "getchaintips status of the branch tip %s; this node would have to reorganize %s block(s); seen for %.0f min"
                % (root, head.get("hash"), head.get("height"), int(head.get("height", height)) - height, status, depth if depth is not None else "?", mins))
        # With an attestation quorum on the active tip the node's deep-fork resolver does not act,
        # so there is nothing to wait for. Under -reorgpolicy=bounded the node may still leave by
        # itself when its stall time is over, so the timer applies there too.
        if (quorum and policy != "bounded") or mins >= o.parked_minutes:
            found.append((2, "parked_branch_heavier", text))
        else:
            found.append((1, "parked_branch_heavier", text + "; ALERT after %.0f min (%s)"
                          % (o.parked_minutes, "reorg policy bounded" if quorum else "no attestation quorum on the active tip")))
    for r in list(st.get("parked_since", {})):
        if r not in seen_roots:
            del st["parked_since"][r]
    if parked and not any(f[1].startswith("parked_branch") for f in found):
        found.append((0, "parked_branches", "%d parked branch(es): %d not heavier than the active tip, %d not read"
                      % (len(parked), len(parked) - unread, unread)))

    # What the node itself reports (getblockchaininfo).
    twin = bi.get("better_work_twin_local_commitment") or {}
    if bi.get("better_work_twin_blocked_by_local_commitment"):
        twin_stored = False
        try:
            twin_stored = has_body(rpc(cli, "getblockheader", twin["better_work_twin_hash"]))
        except (NodeError, KeyError, TypeError):
            pass
        found.append((2 if twin_stored and policy != "bounded" else 1, "better_work_twin_blocked",
                      "the node reports better_work_twin_blocked_by_local_commitment: fork height %s, this node's block %s, heavier twin %s (branch height %s, %s)"
                      % (twin.get("fork_height", "?"), twin.get("local_committed_hash", "?"), twin.get("better_work_twin_hash", "?"), twin.get("better_work_height", "?"),
                         "body stored" if twin_stored else "body not stored on this node")))
    if bi.get("competing_heavier_header"):
        found.append((2 if still >= o.stall_minutes * 60 else 1, "competing_heavier_header",
                      "the node reports a heavier header chain that it has not connected (behind_best_header %s); tip unchanged for %.0f min"
                      % (bi.get("behind_best_header", "?"), still / 60)))
    elif bi.get("is_stale"):
        found.append((0 if ibd else 1, "is_stale", "the node reports is_stale"))

    gap = headers - height
    if ibd:
        found.append((0, "initial_sync", "node reports initial block download: the stall rule is off"))
    elif still >= o.stall_minutes * 60 and gap >= o.behind:
        found.append((2, "tip_stalled_headers_ahead",
                      "tip has not moved for %.0f min while headers are %d ahead (blocks %d, headers %d)" % (still / 60, gap, height, headers)))
    elif still >= o.stall_minutes * 60:
        found.append((1, "no_new_block", "no new block for %.0f min (blocks %d, headers %d)" % (still / 60, height, headers)))
    elif gap >= o.behind:
        found.append((1, "headers_ahead", "headers are %d ahead of blocks (blocks %d, headers %d); tip last moved %.0f min ago" % (gap, height, headers, still / 60)))

    if o.peers_ahead > 0 and not ibd:
        try:
            peers = rpc(cli, "getpeerinfo")
            aheadp = [p for p in peers if max(p.get("synced_headers", -1), p.get("synced_blocks", -1)) >= height + o.behind]
            if len(aheadp) >= o.peers_ahead:
                best = max(max(p.get("synced_headers", -1), p.get("synced_blocks", -1)) for p in aheadp)
                found.append((2 if still >= o.stall_minutes * 60 else 1, "peers_ahead",
                              "%d of %d peer(s) are %d or more blocks ahead of this node (best %d, this node %d); tip unchanged for %.0f min"
                              % (len(aheadp), len(peers), o.behind, best, height, still / 60)))
        except (NodeError, TypeError, ValueError):
            pass

    for code in fi.get("warnings") or []:
        if code in o.ignore_warning:
            continue
        setup = code in SETUP_CODES
        found.append((1 if (o.setup_warnings or not setup) else 0, "warning:" + code,
                      "getfinalityinfo %s: %s" % ("setup note" if setup else "warning", code)))
    rec = fi.get("recovery") or {}
    if rec.get("state") == "armed":
        found.append((0, "recovery_armed", "automatic reorg recovery is armed (mode %s, initial depth %s)" % (rec.get("mode"), rec.get("initial_reorg_depth"))))
    if tip.get("has_quorum") and fi.get("single_key_pin") and any(f[1] == "parked_branch_heavier" for f in found):
        found.append((0, "note", "the active tip has an attestation quorum under a single-key pin (threshold %s)" % fi.get("threshold")))

    level = max([f[0] for f in found] or [0])
    codes = ",".join(sorted({f[1] for f in found if f[0] == level and level > 0})) or "-"
    summary = "%s height=%s headers=%s tip_age_min=%.0f parked=%d mode=%s %s" % (
        LEVELS[level], height, headers, still / 60, len(parked), fi.get("matmul_validation_mode", "?"), codes)
    lines = ["  [%s] %s" % (LEVELS[f[0]], f[2]) for f in sorted(found, key=lambda f: -f[0])]
    return level, summary, lines


class Parser(argparse.ArgumentParser):
    def error(self, message):
        # Exit code 2 means ALERT here, so a usage error must not use it.
        self.print_usage(sys.stderr)
        self.exit(3, "%s: error: %s\n" % (self.prog, message))


def main():
    a = Parser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument("--cli", default="btx-cli", help='how to call btx-cli, for example "btx-cli -datadir=/srv/btx"')
    a.add_argument("--once", action="store_true", help="one pass, then exit with the level as exit code")
    a.add_argument("--interval", type=int, default=60, help="seconds between passes (default 60)")
    a.add_argument("--stall-minutes", type=float, default=20, help="tip unchanged for this long counts as stalled (default 20)")
    a.add_argument("--behind", type=int, default=6, help="headers minus blocks that counts as behind (default 6)")
    a.add_argument("--parked-minutes", type=float, default=40, help="a heavier parked branch becomes an ALERT after this long; at once when the active tip has an attestation quorum and the reorg policy is not bounded (default 40)")
    a.add_argument("--peers-ahead", type=int, default=2, help="this many peers ahead by --behind blocks counts as a sign (default 2; 0 turns the peer rule off)")
    a.add_argument("--setup-warnings", action="store_true", help="count setup notes (single-key pin, no spare pin member, ...) as WARN")
    a.add_argument("--ignore-warning", action="append", default=[], metavar="CODE", help="getfinalityinfo warning code to leave out (repeatable)")
    a.add_argument("--state", help="file that keeps what earlier passes saw (needed for --once from cron); one run at a time, in a directory only you can write")
    a.add_argument("--exec", dest="hook", help="command to run when the level changes")
    o = a.parse_args()
    try:
        cli = shlex.split(o.cli)
        hook = shlex.split(o.hook) if o.hook else None
    except ValueError as e:
        a.error("cannot parse --cli or --exec: %s" % e)
    if not cli or hook == []:
        a.error("--cli and --exec must not be empty")
    st = {}
    if o.state and os.path.exists(o.state):
        try:
            with open(o.state, encoding="utf8") as f:
                st = json.load(f)
        except (OSError, ValueError):
            st = {}
        if not isinstance(st, dict):
            st = {}
    last = st.get("level")
    while True:
        now = time.time()
        try:
            level, summary, lines = one_pass(cli, st, o, now)
        except NodeError as e:
            level, summary, lines = 3, "UNREACHABLE " + str(e), []
        except (AttributeError, KeyError, TypeError, ValueError) as e:
            level, summary, lines = 3, "UNREACHABLE answer not understood: %s: %s" % (type(e).__name__, " ".join(str(e).split())[:200]), []
        stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now))
        report = "\n".join(["%s %s" % (stamp, summary)] + (lines if level else []))
        print(report, flush=True)
        if hook and level != last and not (last is None and level == 0):
            env = dict(os.environ, BTX_WATCH_LEVEL=(LEVELS + ["UNREACHABLE"])[level], BTX_WATCH_SUMMARY=summary)
            try:
                subprocess.run(hook, input=report + "\n", text=True, encoding="utf8", env=env, timeout=60)
            except (OSError, subprocess.TimeoutExpired) as e:
                print("  hook failed: %s" % e, file=sys.stderr, flush=True)
        last = st["level"] = level
        if o.state:
            tmp = o.state + ".tmp"
            try:
                with open(tmp, "w", encoding="utf8") as f:
                    json.dump(st, f)
                os.replace(tmp, o.state)
            except OSError as e:
                print("  state file not written: %s" % e, file=sys.stderr, flush=True)
        if o.once:
            return level
        time.sleep(max(5, o.interval))


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
