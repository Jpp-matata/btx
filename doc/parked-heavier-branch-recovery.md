# A consensus node that parked the branch the network kept

This page is for the operator of one kind of node: a node that runs
`-matmulvalidation=consensus`, holds its own attestation signer key
(`-matmulattestationsignerkeyfile` or `-matmulattestationsignerkey`), lists no
other trusted signer key, and keeps `-matmultrustedthreshold` at the default
of 1. The reorg protection profile is the default (`emergency`, which parks a
rewrite deeper than 6 blocks). The page shows how to see that such a node
parked the branch the rest of the network follows, what to check before
acting, and the commands that moved the node in the runs. It changes no node
behaviour.

It does not cover:

- trusted mirrors. For those see
  [attestation-refusal-recovery.md](attestation-refusal-recovery.md).
- BCP/1 watch-only coordinators. For those see
  [integrations/incident-recovery.md](integrations/incident-recovery.md),
  which says not to use `invalidateblock` for a parked fork.
- pruned nodes, nodes started from a snapshot, a post-quantum signer key file
  (`-matmulattestationsignerpqfile`) and `-reorgpolicy=observe`. Not run.

An operator reported the state on mainnet in the comments of
[#1582](https://github.com/btxchain/btx/pull/1582), and it was reproduced on
regtest there. Everything marked "run" below was run on regtest, Linux
x86-64, with the `v0.34.18` release binary, the `v0.34.19` prerelease archive
and a build of `dcbfb43a`, on one fork shape: 8 blocks on the node's own
branch, the other branch 6 blocks ahead. The runs set the key with
`-matmulattestationsignerkey` and shortened the deep-fork resolver timings for
regtest, as the script published in that thread does. Nothing here was run on
a mainnet node by the author of this page.

## What the park is for

A branch that would replace more than 6 of the node's blocks can be an attack.
The node cannot tell an honest longer branch from a hostile one, so it parks
the branch and waits. Its own warning says so: "This may indicate a 51% attack
-- raise required confirmations and investigate."

## How to see it

`getblockchaininfo` (run, all three binaries):

| Field | Value in this state |
|---|---|
| `is_stale` | `true` |
| `competing_heavier_header` | `true` |
| `behind_best_header` | above 0 |
| `better_work_twin_blocked_by_local_commitment` | `true` on a node with its own signer key |
| `better_work_twin_local_commitment` | `fork_height`, `local_committed_hash` (this node's block at that height), `better_work_twin_hash` (the other branch's block at that height), `better_work_height` |

`getfinalityinfo` lists the parked branch under `parked_branches` with its
`root`, `tip`, `tip_height` and `depth`. In the runs the `root` was the same
hash as `better_work_twin_hash`, and `active_tip.has_quorum` was `true`.

`getblockcount` alone does not show it. The node keeps answering with the
height of its own branch.

## Why the node may not leave by itself

By source reading (`DeepForkAutoResolveMayAct` in `src/validation.cpp`): the
automatic deep-fork resolver does not act while the active tip, or the other
branch's tip, has an attestation quorum. With `-matmultrustedthreshold=1` and
the node's own key as the only signer key, the node's own signature on its tip
is such a quorum. The signature is stored, so a restart with the same key does
not change it (run).

Set-ups that moved by themselves in the runs:

- the node's own key plus a second signer's key, with threshold 2
- the node's own key plus a second signer's key, with threshold 1, where the
  second signer had signed the other branch
- `-reorgpolicy=bounded`, once the stall time was over (see below)

## Before you act

The two commands below make the node leave a branch it has checked and signed.
Run them only when you are sure the other branch is the network's.

1. Take `fork_height`, `local_committed_hash` and `better_work_twin_hash`
   from `getblockchaininfo`. Take the parked `tip` and `tip_height` from
   `getfinalityinfo`.
2. Ask two sources you do not control for the block hash at `fork_height`
   and at `tip_height`: for example another operator's node and a public
   block explorer. Both must give `better_work_twin_hash` at `fork_height`
   and the parked `tip` at `tip_height`. A source that takes its chain from
   this node is not a second source. In the mainnet report the explorer
   behind the node froze together with it.
3. Check that the node holds the whole branch: in `getchaintips` the entry for
   the parked `tip` has the status `valid-fork` or `valid-headers`, not
   `headers-only`. In the runs it was `valid-headers`.

If either source gives any other hash, if the two sources disagree, or if a
check cannot be done, do not act.

Do not use these commands for a different stall. This page is only for the
state in the table above, on the node described at the top. Other project
texts say more, and this page does not replace them:

- [release-notes.md](release-notes.md), "Case A": do not invalidate a block
  of the chain the network follows. The node then refuses that chain until
  `reconsiderblock` undoes it. Swapping the two hashes below does that.
- [release-notes.md](release-notes.md), "Case C": a stall where
  `invalidateblock` is harmful.
- [integrations/incident-recovery.md](integrations/incident-recovery.md), for
  BCP/1 watch-only coordinators: do not use `invalidateblock` as a workaround
  for a listing incident, a parked fork or a production stall.
- [attestation-refusal-recovery.md](attestation-refusal-recovery.md), for
  trusted mirrors: do not invalidate a block to make a stalled node advance.
- [design/0.34-operator-safeguards.md](design/0.34-operator-safeguards.md),
  section 5, names `reconsiderblock` for a park deeper than 6 blocks on a
  consensus miner. On the node described here `reconsiderblock` alone did not
  move the node in the runs (see below).
- [release-notes/release-notes-0.34.5.md](release-notes/release-notes-0.34.5.md)
  describes recovery from a parked deep fork with no operator action. The
  state on this page is one where the node did not recover by itself in the
  runs.

## Leaving it (`-reorgpolicy=legacy`, the default)

Two commands. They are the two commands from the mainnet report, and they were
run on all three binaries.

```
btx-cli invalidateblock <local_committed_hash>
btx-cli reconsiderblock <better_work_twin_hash>
```

Note both hashes before `invalidateblock`. By source reading the node stops
reporting `better_work_twin_local_commitment` after it, because the other
branch then extends the node's tip.

After `invalidateblock` the node goes back to the block below `fork_height`.
In the runs it was still there 2 seconds later. In the mainnet report it did
not move onto the parked branch either. After `reconsiderblock` the node
connects the stored branch and follows the network. No restart is needed.

The node's own warning in this state says: "Preferred recovery is one
invalidateblock of the losing fork-child (disconnect auto-releases mint
slots)." That is the `invalidateblock` above. With the other branch parked,
`reconsiderblock` was needed as well.

`reconsiderblock <better_work_twin_hash>` without `invalidateblock` did not
move the node (run, all three binaries).

A restart between the two commands was not run. By source reading the invalid
mark and the park are both stored on disk.

If the wrong block was invalidated, run `reconsiderblock` on that same hash.
Do not invalidate another block.

## Check the result

- `getblockhash <fork_height>` gives `better_work_twin_hash`.
- `getblockcount` gives the height your two outside sources give.
- `getfinalityinfo` lists no parked branch.

Run, all three binaries: two blocks after the exit `getfinalityinfo` showed
`active_tip.has_quorum` `true`, the signed frontier on the active chain and no
parked branch. Right after the exit the node showed the warning
`signed_frontier_off_active_chain` in most runs, on each of the three
binaries. It was gone two blocks later.

## Clean up

Do this only after the three checks above pass.

```
btx-cli reconsiderblock <local_committed_hash>
```

`invalidateblock` left the old branch marked invalid. That mark is local and
stays until it is cleared. Run, all three binaries: after this command
`getchaintips` shows the old branch as `valid-fork`, the list of parked
branches is empty, and the node keeps following the network.

## Also seen in the runs: a restart without the signer key

A node that was stopped and started again without
`-matmulattestationsignerkey` moved to the other branch by its own deep-fork
rules and followed the network (run, all three binaries). Those rules still
require that the node has replayed the other branch itself or has seen it
arrive live. This page does not give it as a procedure, for these reasons:

- Putting the key back was not run.
- By source reading (`NotifyActiveChainBlockDisconnected` in
  `src/node/matmul_trusted_attestations.cpp`), the node withdraws its own
  signatures on the blocks it leaves only when it leaves them with the key
  loaded, as `invalidateblock` does. What the node does with those stored
  signatures once the key is back was not run.
- In the runs the signer key option was the only place the node got a signer
  key from, and `-matmulattestationserve=1` was taken out together with it.
  The key file form was not run.
- The node signs nothing while it runs without the key.
- On a real network the node has to replay the whole other branch. Whether
  and when it then moves was not run.

## With `-reorgpolicy=bounded`

Run: a signer under this policy left the losing branch by itself once the
stall time was over. No command was needed. With `-reorgstallseconds=5` that
was run on all three binaries. With `120` and with the default `900` it was
run on the `v0.34.18` release and on the `dcbfb43a` build: at the default the
node moved about 15 minutes after it had last connected a block. So under this
policy, wait for the stall time and watch `getreorgrecoverystatus` before any
command.

`preparereorg` and `executereorg` work only under this policy. Under `legacy`
`preparereorg` answers `reorgpolicy is not bounded`. By source reading,
`executereorg` authorizes one exact target block for 600 seconds and does not
move the node by itself. In the runs the node had not moved 10 seconds after
`executereorg`. It moved after `reconsiderblock <target>` while the target was
still the tip of the other branch. When one more block had arrived on that
branch before `reconsiderblock`, the node parked the branch again.

The runs were 8 blocks deep. `-reorgrecoverymaxdepth` (default 72) is the
ceiling for automatic recovery under this policy. Nothing deeper than 8 blocks
was run.

## What this page does not settle

- Any change to the automatic resolver. That is chain selection policy. This
  page describes the node as it is.
- Any state of a trusted mirror or of a BCP/1 coordinator.
- Behaviour on a pruned node or a node started from a snapshot. Not run.
- A fork deeper than 8 blocks, the two commands on a node that had been
  restarted since the park, and the signer key file forms. Not run.
