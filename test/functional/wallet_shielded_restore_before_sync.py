#!/usr/bin/env python3
# Copyright (c) 2026 The BTX developers
# Distributed under the MIT software license, see the accompanying
# file COPYING or https://opensource.org/license/mit/.
"""Shielded notes after a bundle restore made before the node has synced.

The gap search after a restore only sees the blocks the node has connected.
A node that is still syncing must not finish that search: notes in the
blocks it has not connected yet would never be decrypted.

1. node1 is in initial block download and restores a bundle with a
   passphrase. It then syncs and unlocks; it must show the same notes and
   the same addresses as the original wallet.
2. node1 is out of initial block download, but its tip is behind headers it
   already has. importwalletbundle into an encrypted wallet there, then sync
   and unlock; the note must show.
"""
from decimal import Decimal

from test_framework.messages import CBlockHeader, from_hex, msg_headers
from test_framework.p2p import P2PInterface
from test_framework.shielded_utils import (
    SHIELDED_WALLET_PASSPHRASE,
    encrypt_and_unlock_wallet,
    ensure_ring_diversity,
    fund_trusted_transparent_balance,
)
from test_framework.test_framework import BitcoinTestFramework
from test_framework.util import assert_equal, assert_greater_than


class WalletShieldedRestoreBeforeSyncTest(BitcoinTestFramework):
    def add_options(self, parser):
        self.add_wallet_options(parser)

    def set_test_params(self):
        self.num_nodes = 2
        self.setup_clean_chain = True
        self.extra_args = [["-autoshieldcoinbase=0", "-regtestshieldedmatrictdisableheight=500"]] * 2
        # Native v2_send proof generation exceeds the default RPC client timeout.
        self.rpc_timeout = 600

    def skip_test_if_missing_module(self):
        self.skip_if_no_wallet()

    def setup_network(self):
        # node1 starts unconnected, so it can restore while it is behind.
        self.setup_nodes()

    def zbal(self, wallet):
        return Decimal(wallet.z_getbalance()["balance"])

    def zaddrs(self, wallet):
        return sorted(entry["address"] for entry in wallet.z_listaddresses())

    def make_bundle(self, name, pay, d, mine_addr):
        """An encrypted wallet on node0 with five shielded addresses, paid
        pay[index] on each listed index. Returns its addresses and bundle path."""
        node0 = self.nodes[0]
        node0.createwallet(wallet_name=name, descriptors=True)
        wallet = encrypt_and_unlock_wallet(node0, name)
        addrs = [wallet.z_getnewaddress() for _ in range(5)]
        for index, amount in pay.items():
            d.z_shieldfunds(amount, addrs[index])
        self.generatetoaddress(node0, 1, mine_addr, sync_fun=self.no_op)
        assert_equal(self.zbal(wallet), sum(pay.values()))
        path = node0.datadir_path / f"{name}.btxwallet.json"
        wallet.exportwalletbundle(str(path), None, 1)
        return addrs, str(path)

    def run_test(self):
        node0, node1 = self.nodes
        assert node1.getblockchaininfo()["initialblockdownload"]

        node0.createwallet(wallet_name="d", descriptors=True)
        d = encrypt_and_unlock_wallet(node0, "d")
        mine_addr = d.getnewaddress()
        fund_trusted_transparent_balance(self, node0, d, mine_addr, Decimal("10.0"), sync_fun=self.no_op)
        ensure_ring_diversity(self, node0, d, mine_addr, d.z_getnewaddress())

        self.log.info("node1 restores a bundle while it is in initial block download")
        addrs, path = self.make_bundle("orig", {1: Decimal("1.0"), 3: Decimal("0.5")}, d, mine_addr)
        assert_equal(node1.getblockcount(), 0)
        assert node1.getblockchaininfo()["initialblockdownload"]
        node1.restorewalletbundle("rest", path, None, True, SHIELDED_WALLET_PASSPHRASE)
        rest = node1.get_wallet_rpc("rest")

        self.log.info("node1 syncs and unlocks: same notes and addresses as the original wallet")
        self.connect_nodes(1, 0)
        self.sync_blocks()
        assert not node1.getblockchaininfo()["initialblockdownload"]
        rest.walletpassphrase(SHIELDED_WALLET_PASSPHRASE, 999000)
        assert_equal(self.zbal(rest), Decimal("1.5"))
        assert_equal(rest.z_getbalance()["note_count"], 2)
        # A complete search keeps the keys up to the highest note, as on a node
        # that restores after it has synced.
        assert_equal(self.zaddrs(rest), sorted(addrs[:4]))

        self.log.info("node1 imports a bundle while its tip is behind headers it already has")
        node1.createwallet(wallet_name="dst", descriptors=True)
        dst = encrypt_and_unlock_wallet(node1, "dst")
        assert_equal(dst.z_listaddresses(), [])
        self.disconnect_nodes(1, 0)
        addrs2, path2 = self.make_bundle("orig2", {2: Decimal("0.7")}, d, mine_addr)
        self.generatetoaddress(node0, 2, mine_addr, sync_fun=self.no_op)
        # MatMul chains refuse submitheader: a P2P peer hands node1 the headers
        # of node0's new blocks and no block.
        msg = msg_headers()
        for height in range(node1.getblockcount() + 1, node0.getblockcount() + 1):
            msg.headers.append(from_hex(CBlockHeader(), node0.getblockheader(node0.getblockhash(height), verbose=False)))
        headers_peer = node1.add_p2p_connection(P2PInterface())
        headers_peer.send_message(msg)
        tip_hash = node0.getbestblockhash()
        self.wait_until(lambda: any(t["hash"] == tip_hash and t["status"] == "headers-only" for t in node1.getchaintips()))
        node1.disconnect_p2ps()
        info = node1.getblockchaininfo()
        assert not info["initialblockdownload"]
        assert_equal(info["headers"], node0.getblockcount())
        assert_greater_than(info["headers"], info["blocks"])
        dst.importwalletbundle(path2, True)

        self.log.info("node1 syncs and unlocks: the imported note shows")
        self.connect_nodes(1, 0)
        self.sync_blocks()
        dst.walletlock()
        dst.walletpassphrase(SHIELDED_WALLET_PASSPHRASE, 999000)
        assert_equal(self.zbal(dst), Decimal("0.7"))
        assert_equal(self.zaddrs(dst), sorted(addrs2[:3]))


if __name__ == "__main__":
    WalletShieldedRestoreBeforeSyncTest(__file__).main()
