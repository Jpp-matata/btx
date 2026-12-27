#!/usr/bin/env python3
# Copyright (c) 2026 The BTX developers
# Distributed under the MIT software license, see the accompanying
# file COPYING or https://opensource.org/license/mit/.
"""Test contrib/mining/finality-watch.py against built nodes.

node0: miner of the branch the network keeps
node1: consensus validator with a local attestation signer (threshold 1)
node2: the same validator without a signer
node3: as node1, with -reorgpolicy=bounded

node1, node2 and node3 mine 8 blocks of their own and see every block of
node0's branch as it is mined, until that branch is 6 blocks longer. node2
moves to it. node1 and node3 park it and stay, because their own signature
gives their tip a quorum.

The script must say ALERT on node1 and OK on node0 and node2. On node3 it must
say WARN, because a node with the bounded policy can still leave by itself when
its stall time is over. After invalidateblock and reconsiderblock on node1, and
one more block, the script must say OK there too.

This test relies on node1 staying on the losing branch. A change that lets
such a node leave by itself changes what this test has to expect.
"""

from pathlib import Path
import shlex
import subprocess
import sys

from test_framework.test_framework import BitcoinTestFramework
from test_framework.util import assert_equal
from test_framework.wallet_util import generate_keypair

ACT, OFF, FORK, SUFFIX, LEAD = 6, 2_147_483_647, 12, 8, 6
SIGNER_WARNING = ("Warning: -matmulattestationsignerkey exposes an online signing key through process/config surfaces; "
                  "use a permission-restricted -matmulattestationsignerkeyfile.")


class FinalityWatchTest(BitcoinTestFramework):
    def set_test_params(self):
        self.num_nodes = 4
        self.setup_clean_chain = True
        wif, _ = generate_keypair(wif=True)
        wif_bounded, _ = generate_keypair(wif=True)
        common = ["-test=matmulstrict", "-test=matmuldgw", "-matmulasyncverify=1", "-regtestmatmulbindingheight=2",
                  "-regtestmatmulproductdigestheight=2", "-regtestmatmulrequireproductpayload=0",
                  f"-regtestmatmulv4height={ACT}", f"-regtestbmx4cheight={ACT}", f"-regtestdrltheight={OFF}",
                  f"-regtestrcheight={ACT}", f"-regtestrccoupledheight={OFF}", "-regtestrcprofile=1", "-regtestrctoydims=1",
                  "-regtestrccoupledtoydims=0", "-regtestmatmulltsealaspow=0", "-regtestmatmulv4dimension=128",
                  "-regtestreorgprotectionstartheight=5", "-reorgprotectionprofile=emergency", "-parkdeepreorg=1",
                  "-maxreorgdepthpark=6", "-matmulvalidation=consensus", "-randomtiebreak=0",
                  "-reorghysteresisdepth=0", "-reorghysteresisworkmargin=0", "-cadenceburstmax=0",
                  "-deepforkautoresolvesustain=5", "-deepforkautoresolvefreshness=100000", "-deepforkautoresolveheightslack=2",
                  "-modelnet=0"]
        legacy = common + ["-reorgpolicy=legacy"]
        self.extra_args = [legacy,
                           legacy + [f"-matmulattestationsignerkey={wif}", "-matmulattestationserve=1"],
                           legacy,
                           common + ["-reorgpolicy=bounded", f"-matmulattestationsignerkey={wif_bounded}", "-matmulattestationserve=1"]]

    def skip_test_if_missing_module(self):
        self.skip_if_no_cli()
        self.skip_if_platform_not_posix()

    def setup_network(self):
        self.setup_nodes()

    def give(self, src, dst, block_hash):
        result = dst.submitblock(src.getblock(block_hash, False))
        assert result in (None, "duplicate", "inconclusive"), result

    def script(self):
        return str(Path(self.config["environment"]["SRCDIR"]) / "contrib" / "mining" / "finality-watch.py")

    def watch(self, node, *extra):
        """Run the script once against a node. Return (exit code, output)."""
        cli = shlex.join([str(node.cli.binary), f"-datadir={node.datadir_path}", f"-conf={node.bitcoinconf}"])
        p = subprocess.run([sys.executable, self.script(), "--once", "--cli", cli, *extra],
                           capture_output=True, text=True, encoding="utf8", timeout=120 * self.options.timeout_factor)
        return p.returncode, p.stdout + p.stderr

    def run_test(self):
        net, signer, control, bounded = self.nodes
        victims = (signer, control, bounded)

        self.log.info("Build a fork: 8 blocks on the losing branch, the network branch 6 blocks longer")
        self.generate(net, FORK, sync_fun=self.no_op)
        for node in victims:
            for height in range(1, FORK + 1):
                self.give(net, node, net.getblockhash(height))
            self.wait_until(lambda: node.getblockcount() == FORK)
        for _ in range(SUFFIX):
            for node in victims:
                self.generate(node, 1, sync_fun=self.no_op)
            self.generate(net, 1, sync_fun=self.no_op)
            for node in victims:
                self.give(net, node, net.getbestblockhash())
        for _ in range(LEAD):
            self.generate(net, 1, sync_fun=self.no_op)
            for node in victims:
                self.give(net, node, net.getbestblockhash())
        network_tip = net.getbestblockhash()

        self.log.info("The node without a key moves to the network branch; the two signers park it and stay")
        self.wait_until(lambda: control.getbestblockhash() == network_tip, timeout=120)
        for node in (signer, bounded):
            self.wait_until(lambda: any(t["hash"] == network_tip and t["status"] in ("valid-headers", "valid-fork") for t in node.getchaintips()), timeout=120)
            assert_equal(node.getblockcount(), FORK + SUFFIX)
        parked = signer.getfinalityinfo()["parked_branches"]
        assert_equal(len(parked), 1)
        assert_equal(parked[0]["root"], net.getblockhash(FORK + 1))

        self.log.info("The script says OK on the two nodes that follow the network")
        for node in (net, control):
            code, out = self.watch(node)
            assert code == 0, out
            assert " OK " in out, out

        self.log.info("The script says ALERT on the signer, names both branches and runs the hook")
        hook_out = Path(self.options.tmpdir) / "hook.txt"
        quoted = shlex.quote(str(hook_out))
        code, out = self.watch(signer, "--exec", shlex.join(["sh", "-c", f"cat > {quoted}; echo $BTX_WATCH_LEVEL >> {quoted}"]))
        assert code == 2, out
        assert " ALERT " in out, out
        assert "parked_branch_heavier" in out, out
        assert net.getblockhash(FORK + 1) in out, out
        assert network_tip in out, out
        hook_text = hook_out.read_text(encoding="utf8")
        assert "parked branch has more chainwork than the active tip" in hook_text, hook_text
        assert hook_text.rstrip().endswith("ALERT"), hook_text

        self.log.info("The node's own report names the two blocks, and the script repeats them")
        info = signer.getblockchaininfo()
        assert info["is_stale"]
        assert info["competing_heavier_header"]
        assert info["better_work_twin_blocked_by_local_commitment"]
        commitment = info["better_work_twin_local_commitment"]
        assert_equal(commitment["fork_height"], FORK + 1)
        assert_equal(commitment["local_committed_hash"], signer.getblockhash(FORK + 1))
        assert_equal(commitment["better_work_twin_hash"], net.getblockhash(FORK + 1))
        assert "better_work_twin_blocked" in out, out
        assert commitment["local_committed_hash"] in out, out

        self.log.info("The script does not change the node")
        assert_equal(signer.getblockcount(), FORK + SUFFIX)
        assert_equal(len(signer.getfinalityinfo()["parked_branches"]), 1)

        self.log.info("With the bounded reorg policy the same state is a WARN, because the node can still leave by itself")
        assert_equal(bounded.getreorgrecoverystatus()["mode"], "bounded")
        code, out = self.watch(bounded)
        assert code == 1, out
        assert " WARN " in out, out
        assert "parked_branch_heavier" in out, out
        assert "reorg policy bounded" in out, out
        code, out = self.watch(bounded, "--parked-minutes", "0")
        assert code == 2, out

        self.log.info("A node that cannot be reached gives exit code 3, and so does a usage error")
        missing = Path(self.options.tmpdir) / "no-such-datadir"
        p = subprocess.run([sys.executable, self.script(), "--once", "--cli", shlex.join([str(signer.cli.binary), f"-datadir={missing}"])],
                           capture_output=True, text=True, encoding="utf8", timeout=120 * self.options.timeout_factor)
        assert_equal(p.returncode, 3)
        assert "UNREACHABLE" in p.stdout, p.stdout
        p = subprocess.run([sys.executable, self.script(), "--no-such-option"], capture_output=True, text=True, encoding="utf8", timeout=60)
        assert_equal(p.returncode, 3)

        self.log.info("A state file that cannot be written does not change the result")
        code, out = self.watch(signer, "--state", str(Path(self.options.tmpdir) / "no-such-dir" / "state.json"))
        assert code == 2, out
        assert "state file not written" in out, out

        self.log.info("The operator's two commands move the signer to the network branch")
        signer.invalidateblock(commitment["local_committed_hash"])
        assert_equal(signer.getblockcount(), FORK)
        signer.reconsiderblock(commitment["better_work_twin_hash"])
        self.wait_until(lambda: signer.getbestblockhash() == network_tip, timeout=120)
        code, out = self.watch(signer)
        self.log.info(f"Right after the two commands: exit code {code}: {out.strip()}")
        assert code in (0, 1), out
        assert "parked_branch_heavier" not in out, out

        self.log.info("One block later the script says OK on the signer")
        self.generate(net, 1, sync_fun=self.no_op)
        self.give(net, signer, net.getbestblockhash())
        self.wait_until(lambda: signer.getbestblockhash() == net.getbestblockhash(), timeout=120)
        self.wait_until(lambda: self.watch(signer)[0] == 0, timeout=60)
        code, out = self.watch(signer, "--setup-warnings")
        assert code == 1, out
        assert "collocated_signer_pin" in out, out

        self.stop_node(1, expected_stderr=SIGNER_WARNING)
        self.stop_node(3, expected_stderr=SIGNER_WARNING)


if __name__ == "__main__":
    FinalityWatchTest(__file__).main()
