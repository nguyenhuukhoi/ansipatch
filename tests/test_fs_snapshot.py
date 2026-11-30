"""2.6 #6: filesystem snapshot rollback (LVM thin/thick, btrfs) - helper parsing/decisions with
outputs measured on the lab hosts (Ubuntu 24.04 thin LVM, Ubuntu 24.04 btrfs), server side."""
import json
import os
import sys

import pytest

from app.checkpoints import normalize_checkpoint, normalize_fs_snapshot
from app.rollback import build_preview, fs_plan, split_hosts
from conftest import CHANGED, CHECKPOINT_MARKER, ROOT, make_patch_job

GIB = 1024 ** 3

# ---- lab samples (25/11/2026) ------------------------------------------------------------------
LVM_FINDMNT = "/dev/mapper/vg0-root ext4   rw,relatime,discard,errors=remount-ro,commit=30,stripe=16\n"
LVM_FSTAB = "/dev/mapper/vg0-root / ext4 discard,commit=30,errors=remount-ro 0 1\nLABEL=BOOTLVM /boot ext4 defaults 0 2\n"
LVM_MOUNTS = ("/ /dev/mapper/vg0-root ext4\n/boot /dev/vda2 ext4\n/proc proc proc\n/run tmpfs tmpfs\n"
              "/snap/lxd/123 /dev/loop0 squashfs\n/sys/fs/cgroup cgroup2 cgroup2\n")
# lvs --noheadings --units b --nosuffix --separator '|' -o vg_name,lv_name,lv_attr,pool_lv,lv_size,vg_free,origin
LVS_THIN_ROOT = "  vg0|root|Vwi-aotz--|pool|12884901888|5326766080|\n"
LVS_THIN_VG = ("  vg0|pool|twi-aotz--||15032385536|5326766080|\n  vg0|root|Vwi-aotz--|pool|12884901888|5326766080|\n"
               "  vg0|ansipatch-3|Vwi---tz-k|pool|12884901888|5326766080|root\n")
LVS_THICK_ROOT = "  rl|root|-wi-ao----||8589934592|10737418240|\n"
BTRFS_FINDMNT = "/dev/vda2[/@] btrfs  rw,relatime,discard=async,space_cache=v2,subvolid=256,subvol=/@\n"
BTRFS_FSTAB = "UUID=2a59fe88-89ec-4782-a221-92d41df061ab / btrfs subvol=@,defaults 0 1\n"
BTRFS_MOUNTS = "/ /dev/vda2[/@] btrfs\n/boot/efi /dev/vda15 vfat\n/home /dev/vda2[/@home] btrfs\n"
BTRFS_SHOW_ROOT = """@
\tName: \t\t\t@
\tUUID: \t\t\t5d3c1a8e-0000-4000-8000-000000000001
\tParent UUID: \t\t9f1e2d3c-0000-4000-8000-0000000000aa
\tReceived UUID: \t\t-
\tSubvolume ID: \t\t261
\tParent ID: \t\t5
\tTop level ID: \t\t5
\tSnapshot(s):
"""
GRUB_CFG = """### BEGIN /etc/grub.d/10_linux ###
function gfxmode {
\tset gfxpayload="${1}"
}
menuentry 'Ubuntu' --class ubuntu --class gnu-linux --class gnu --class os $menuentry_id_option 'gnulinux-simple-/dev/mapper/vg0-root' {
\trecordfail
\tlinux\t/vmlinuz-6.8.0-142-generic root=/dev/mapper/vg0-root ro
\tinitrd\t/initrd.img-6.8.0-142-generic
}
submenu 'Advanced options for Ubuntu' $menuentry_id_option 'gnulinux-advanced-/dev/mapper/vg0-root' {
\tmenuentry 'Ubuntu, with Linux 6.8.0-142-generic' --class ubuntu --class gnu-linux --class gnu --class os $menuentry_id_option 'gnulinux-6.8.0-142-generic-advanced-/dev/mapper/vg0-root' {
\t\trecordfail
\t\tif [ x$feature_platform_search_hint = xy ]; then
\t\t  search --no-floppy --fs-uuid --set=root 1234
\t\tfi
\t\tlinux\t/vmlinuz-6.8.0-142-generic root=/dev/mapper/vg0-root ro
\t\tinitrd\t/initrd.img-6.8.0-142-generic
\t}
\tmenuentry 'Ubuntu, with Linux 6.8.0-142-generic (recovery mode)' --class ubuntu $menuentry_id_option 'gnulinux-6.8.0-142-generic-recovery-/dev/mapper/vg0-root' {
\t\tlinux\t/vmlinuz-6.8.0-142-generic root=/dev/mapper/vg0-root ro recovery nomodeset
\t}
\tmenuentry 'Ubuntu, with Linux 6.8.0-90-generic' --class ubuntu $menuentry_id_option 'gnulinux-6.8.0-90-generic-advanced-/dev/mapper/vg0-root' {
\t\tlinux\t/vmlinuz-6.8.0-90-generic root=/dev/mapper/vg0-root ro
\t}
\tmenuentry 'Ubuntu, with Linux 6.8.0-90-generic (recovery mode)' --class ubuntu $menuentry_id_option 'gnulinux-6.8.0-90-generic-recovery-/dev/mapper/vg0-root' {
\t\tlinux\t/vmlinuz-6.8.0-90-generic root=/dev/mapper/vg0-root ro recovery nomodeset
\t}
}
### END /etc/grub.d/10_linux ###
"""


class FakeRun:
    """run() replacement: answers by command prefix, records every call."""

    def __init__(self, answers):
        self.answers, self.calls = answers, []

    def __call__(self, cmd, ok=(0,), timeout=None):
        self.calls.append(cmd)
        for prefix, answer in self.answers:
            if cmd[:len(prefix)] == prefix:
                if isinstance(answer, Exception):
                    raise answer
                return answer if isinstance(answer, tuple) else (0, answer, "")
        return 0, "", ""


def _probe(helper, tmp_path, findmnt, fstab, mounts, lvs=""):
    fstab_path = tmp_path / "fstab"
    fstab_path.write_text(fstab)
    boot = tmp_path / "boot"
    boot.mkdir(exist_ok=True)
    (boot / "vmlinuz-6.8.0-142-generic").write_text("k")
    run = FakeRun([(["findmnt", "-no"], findmnt), (["findmnt", "-rn"], mounts), (["lvs"], lvs)])
    return helper.fs_probe(run, str(fstab_path), str(boot)), run


# ---- parsing ------------------------------------------------------------------------------------
def test_parse_findmnt_fstab_and_dm_names(helper):
    assert helper.parse_findmnt_root(LVM_FINDMNT)[:2] == ("/dev/mapper/vg0-root", "ext4")
    src, fstype, opts = helper.parse_findmnt_root(BTRFS_FINDMNT)
    assert (src, fstype) == ("/dev/vda2[/@]", "btrfs") and helper.mount_option(opts, "subvolid") == "256"
    assert helper.btrfs_source(src) == ("/dev/vda2", "@") and helper.btrfs_source("/dev/vdb") == ("/dev/vdb", None)
    assert helper.parse_fstab_root(BTRFS_FSTAB)[2] == "subvol=@,defaults"
    assert helper.parse_fstab_root("# / nothing\n/dev/sda1 /boot ext4 defaults 0 2\n") is None
    assert helper.split_dm_name("vg0-root") == ("vg0", "root")
    assert helper.split_dm_name("my--vg-lv--a") == ("my-vg", "lv-a")
    assert helper.split_dm_name("nodash") is None
    assert helper.lvm_from_source("/dev/mapper/rl-root") == ("rl", "root")
    assert helper.lvm_from_source("/dev/vg0/root") == ("vg0", "root")
    assert helper.lvm_from_source("/dev/vda1") is None and helper.lvm_from_source("/dev/disk/by-uuid/x") is None


def test_parse_lvs(helper):
    rows = helper.parse_lvs(LVS_THIN_VG)
    assert [r["lv_name"] for r in rows] == ["pool", "root", "ansipatch-3"]
    assert rows[1]["pool_lv"] == "pool" and rows[1]["lv_size"] == 12884901888 and rows[1]["vg_free"] == 5326766080
    assert rows[2]["origin"] == "root"
    suffixed = helper.parse_lvs("  vg0|root|-wi-ao----||12884901888B|5326766080B|\n")
    assert suffixed[0]["lv_size"] == 12884901888 and suffixed[0]["pool_lv"] == ""
    assert helper.lv_invalid("swi-I-s---") and helper.lv_invalid("swi-S-s---")
    assert not helper.lv_invalid("Swi-a-s---") and not helper.lv_invalid("Vwi---tz-k")  # S first = merging


def test_classify_mounts(helper):
    mounts = helper.parse_mounts(LVM_MOUNTS + "/var /dev/mapper/vg0-var xfs\n/srv/my\\x20data /dev/vdc1 ext4\n")
    boot, split, other = helper.classify_mounts(mounts)
    assert boot is True and split == ["/var"] and other == ["/srv/my data"]
    assert helper.classify_mounts(helper.parse_mounts(BTRFS_MOUNTS)) == (False, [], ["/home"])


# ---- probe --------------------------------------------------------------------------------------
def test_probe_thin_lvm_root(helper, tmp_path):
    info, run = _probe(helper, tmp_path, LVM_FINDMNT, LVM_FSTAB, LVM_MOUNTS, LVS_THIN_ROOT)
    assert info["supported"] and info["type"] == "lvm-thin" and (info["vg"], info["lv"], info["pool"]) == ("vg0", "root", "pool")
    assert info["boot_separate"] is True and info["boot_kernels"] == ["6.8.0-142-generic"] and info["warnings"] == []
    assert run.calls[2][-1] == "vg0/root" and "--separator" in run.calls[2]


def test_probe_thick_lvm_and_refusals(helper, tmp_path):
    info, _ = _probe(helper, tmp_path, "/dev/mapper/rl-root xfs rw\n", "", "/ /dev/mapper/rl-root xfs\n", LVS_THICK_ROOT)
    assert info["type"] == "lvm-thick" and info["vg_free"] == 10 * GIB and info["supported"]
    info, _ = _probe(helper, tmp_path, "/dev/vda1 ext4 rw\n", "", "/ /dev/vda1 ext4\n")
    assert info["type"] == "none" and not info["supported"] and "not LVM or btrfs" in info["reason"]
    info, _ = _probe(helper, tmp_path, LVM_FINDMNT, LVM_FSTAB, LVM_MOUNTS + "/usr /dev/mapper/vg0-usr ext4\n",
                     LVS_THIN_ROOT)
    assert not info["supported"] and "/usr is on another volume" in info["reason"]


def test_probe_btrfs_decides_from_fstab_not_live_options(helper, tmp_path):
    # the live options always show subvolid= AND subvol= (kernel): only /etc/fstab matters
    info, _ = _probe(helper, tmp_path, BTRFS_FINDMNT, BTRFS_FSTAB, BTRFS_MOUNTS)
    assert info["supported"] and info["type"] == "btrfs" and (info["subvol"], info["device"]) == ("@", "/dev/vda2")
    assert "not part of the root snapshot" in info["warnings"][0] and "/home" in info["warnings"][0]
    info, _ = _probe(helper, tmp_path, BTRFS_FINDMNT, "UUID=x / btrfs subvolid=256,defaults 0 1\n", BTRFS_MOUNTS)
    assert not info["supported"] and "subvolid=" in info["reason"]
    info, _ = _probe(helper, tmp_path, "/dev/vda2 btrfs rw,subvolid=5,subvol=/\n", "UUID=x / btrfs defaults 0 1\n",
                     "/ /dev/vda2 btrfs\n")
    assert not info["supported"] and "default subvolume" in info["reason"]


# ---- create / prune -----------------------------------------------------------------------------
def _info(**kw):
    base = {"type": "lvm-thin", "supported": True, "reason": None, "vg": "vg0", "lv": "root", "pool": "pool",
            "lv_size": 12884901888, "vg_free": 5326766080, "subvol": None, "device": "/dev/mapper/vg0-root",
            "boot_separate": True, "running_kernel": "6.8.0-142-generic", "boot_kernels": ["6.8.0-142-generic"],
            "split_mounts": [], "other_mounts": [], "warnings": []}
    base.update(kw)
    return base


def test_create_thin_replaces_the_old_snapshot(helper):
    run = FakeRun([(["lvs"], LVS_THIN_VG.replace("ansipatch-3", "ansipatch-3") + "  vg0|ansipatch-12|Vwi---tz-k|pool|1|1|root\n")])
    snap, removed, warnings = helper.fs_snapshot_create(_info(), 12, 4, run)
    assert run.calls[0] == ["lvcreate", "-s", "-n", "ansipatch-12", "vg0/root"]  # thin: no size
    assert ["lvremove", "-y", "vg0/ansipatch-3"] in run.calls and removed == ["ansipatch-3"]
    assert snap["name"] == "ansipatch-12" and warnings == []
    record = helper.fs_record(_info(), snap, removed, warnings)
    stored = normalize_fs_snapshot(record, 12)
    assert stored["name"] == "ansipatch-12" and stored["replaced"] == ["ansipatch-3"]


def test_create_thick_size_and_low_space(helper):
    run = FakeRun([(["lvs"], "")])
    snap, _, _ = helper.fs_snapshot_create(_info(type="lvm-thick", pool=None, vg_free=10 * GIB), 7, 4, run)
    assert run.calls[0] == ["lvcreate", "-s", "-L", "4096m", "-n", "ansipatch-7", "vg0/root"]
    assert snap["size_bytes"] == 4 * GIB
    run = FakeRun([(["lvs"], "")])
    snap, _, _ = helper.fs_snapshot_create(_info(type="lvm-thick", pool=None, vg_free=int(2.5 * GIB)), 7, 4, run)
    assert run.calls[0][3] == "2560m"  # min(free, max)
    run = FakeRun([])
    snap, removed, warnings = helper.fs_snapshot_create(_info(type="lvm-thick", vg_free=GIB // 2), 7, 4, run)
    assert snap is None and run.calls == [] and "only 0.5 GiB free in VG vg0" in warnings[0]
    snap, _, warnings = helper.fs_snapshot_create(_info(supported=False, reason="nope"), 7, 4, run)
    assert snap is None and warnings == ["nope"]


def test_create_btrfs_on_the_top_level(helper, tmp_path):
    top = tmp_path / "ansipatch-top-9"
    (top / ".ansipatch" / "snap-4").mkdir(parents=True)  # the previous snapshot
    run = FakeRun([])
    snap, removed, _ = helper.fs_snapshot_create(_info(type="btrfs", vg=None, lv=None, subvol="@", device="/dev/vda2"),
                                                 9, 4, run, top_base=str(tmp_path))
    assert run.calls[0] == ["mount", "-o", "subvolid=5", "/dev/vda2", str(top)]
    assert ["btrfs", "subvolume", "snapshot", "-r", os.path.join(str(top), "@"),
            os.path.join(str(top), ".ansipatch", "snap-9")] in run.calls
    assert ["btrfs", "subvolume", "delete", os.path.join(str(top), ".ansipatch", "snap-4")] in run.calls
    assert run.calls[-1] == ["umount", str(top)] and snap["name"] == "snap-9" and removed == ["snap-4"]


def test_prune_keeps_known_and_newer_snapshots(helper):
    vg = ("  vg0|ansipatch-3|Vwi---tz-k|pool|1|1|root\n  vg0|ansipatch-5|Vwi---tz-k|pool|1|1|root\n"
          "  vg0|ansipatch-30|Vwi---tz-k|pool|1|1|root\n  vg0|root|Vwi-aotz--|pool|1|1|\n")
    run = FakeRun([(["lvs"], vg)])
    out = helper.fs_prune(_info(), 20, [5], run_fn=run)
    assert out["removed"] == [3] and ["lvremove", "-y", "vg0/ansipatch-3"] in run.calls  # 30 > 20: a running patch
    run = FakeRun([(["lvs"], vg)])
    assert helper.fs_prune(_info(), 20, [5, 3], remove=5, run_fn=run)["removed"] == [5]
    assert helper.fs_prune(_info(type="none", supported=False), 20, [])["removed"] == []


# ---- verify / merge / after the reboot ---------------------------------------------------------
PLAN_LVM = {"type": "lvm-thin", "vg": "vg0", "lv": "root", "name": "ansipatch-3", "subvol": None, "device": None,
            "boot_separate": True, "kernel": "6.8.0-90-generic"}
PLAN_BTRFS = {"type": "btrfs", "vg": None, "lv": None, "name": "snap-9", "subvol": "@", "device": "/dev/vda2",
              "boot_separate": False, "kernel": "6.8.0-90-generic"}


def test_load_fs_plan_validates(helper, tmp_path):
    path = tmp_path / "plan.json"
    path.write_text(json.dumps(PLAN_LVM))
    assert helper.load_fs_plan(str(path))["name"] == "ansipatch-3"
    for bad in (dict(PLAN_LVM, name="ansipatch-3; rm -rf /"), dict(PLAN_LVM, vg="vg0 --force"),
                dict(PLAN_BTRFS, subvol="../x"), dict(PLAN_LVM, type="zfs")):
        path.write_text(json.dumps(bad))
        with pytest.raises(helper.HelperError):
            helper.load_fs_plan(str(path))


def test_verify_lvm(helper, monkeypatch):
    info = _info()
    monkeypatch.setattr(helper, "fs_probe", lambda run_fn=None, **kw: info)
    run = FakeRun([(["lvs"], LVS_THIN_VG)])
    assert helper.fs_verify(PLAN_LVM, 20, run)["ok"]
    with pytest.raises(helper.HelperError, match="is gone"):
        helper.fs_verify(dict(PLAN_LVM, name="ansipatch-4"), 20, run)
    full = FakeRun([(["lvs"], "  vg0|ansipatch-3|swi-I-s---||1|1|root\n")])
    info["type"] = "lvm-thick"
    with pytest.raises(helper.HelperError, match="invalid"):
        helper.fs_verify(dict(PLAN_LVM, type="lvm-thick"), 20, full)
    info["type"] = "lvm-thin"
    other = FakeRun([(["lvs"], "  vg0|ansipatch-3|Vwi---tz-k|pool|1|1|home\n")])
    with pytest.raises(helper.HelperError, match="belongs to home"):
        helper.fs_verify(PLAN_LVM, 20, other)


def test_merge_lvm_and_btrfs(helper, tmp_path):
    run = FakeRun([(["lvconvert"], (0, "  Delaying merge since origin is open.\n", ""))])
    assert helper.fs_merge(PLAN_LVM, 20, run)["merged"] and run.calls == [["lvconvert", "--merge", "vg0/ansipatch-3"]]
    top = tmp_path / "ansipatch-top-20"
    (top / "@").mkdir(parents=True)
    (top / ".ansipatch" / "snap-9").mkdir(parents=True)

    def snapshot_ok(cmd, ok=(0,), timeout=None):
        if cmd[:3] == ["btrfs", "subvolume", "snapshot"]:
            os.mkdir(cmd[4])
        return 0, "", ""

    (top / "@" / "old-root-marker").write_text("x")
    seen = []

    def snapshot_checked(cmd, ok=(0,), timeout=None):
        if cmd[:3] == ["btrfs", "subvolume", "snapshot"]:
            # review F-08: the writable copy is made while the root still has its name
            seen.append(((top / "@").is_dir(), (top / "@.pre-rollback-20").exists()))
        return snapshot_ok(cmd, ok, timeout)

    assert helper.fs_merge(PLAN_BTRFS, 20, snapshot_checked, top_base=str(tmp_path))["merged"]
    assert seen == [(True, False)]
    assert (top / "@.pre-rollback-20" / "old-root-marker").is_file()  # the old root, renamed aside
    assert (top / "@").is_dir() and not (top / "@" / "old-root-marker").exists()  # the copy has the name
    assert not (top / "@.new-20").exists()
    # a failing snapshot changes nothing: the root keeps its name, no copy is left
    os.rmdir(top / "@")
    os.rename(top / "@.pre-rollback-20", top / "@")
    failing = FakeRun([(["btrfs", "subvolume", "snapshot"], helper.HelperError("no space"))])
    with pytest.raises(helper.HelperError):
        helper.fs_merge(PLAN_BTRFS, 20, failing, top_base=str(tmp_path))
    assert (top / "@" / "old-root-marker").is_file() and not (top / "@.pre-rollback-20").exists()
    snap_calls = [c for c in failing.calls if c[:3] == ["btrfs", "subvolume", "snapshot"]]
    assert snap_calls == [["btrfs", "subvolume", "snapshot", os.path.join(str(top), ".ansipatch", "snap-9"),
                           os.path.join(str(top), "@.new-20")]]
    # a copy left by an earlier attempt of the same job is deleted first, then made again
    (top / "@.new-20").mkdir()
    rerun = []

    def recorder(cmd, ok=(0,), timeout=None):
        rerun.append(cmd)
        if cmd[:3] == ["btrfs", "subvolume", "delete"]:
            os.rmdir(cmd[3])
        return snapshot_ok(cmd, ok, timeout)

    assert helper.fs_merge(PLAN_BTRFS, 20, recorder, top_base=str(tmp_path))["merged"]
    ops = [c[:3] for c in rerun if c[0] == "btrfs"]
    assert ops == [["btrfs", "subvolume", "delete"], ["btrfs", "subvolume", "snapshot"]]


def test_btrfs_switch_interrupted_between_the_renames_is_finished(helper, tmp_path, monkeypatch):
    """F-08 recovery: '@' missing, '@.new-<job>' present (killed between the two renames)."""
    top = tmp_path / "ansipatch-top-21"
    (top / "@.pre-rollback-20").mkdir(parents=True)
    (top / "@.new-20").mkdir()
    (top / ".ansipatch" / "snap-9").mkdir(parents=True)
    note = helper.btrfs_finish_switch(str(top), "@")
    assert note == "finished an interrupted root switch: @.new-20 renamed to @"
    assert (top / "@").is_dir() and not (top / "@.new-20").exists()
    assert helper.btrfs_finish_switch(str(top), "@") is None  # nothing to do any more
    os.rmdir(top / "@")
    with pytest.raises(helper.HelperError, match="missing - repair by hand"):
        helper.btrfs_finish_switch(str(top), "@")  # no copy: never guess
    # fs_verify (first step of a new rollback-fs run) repairs it and reports a warning
    (top / "@.new-20").mkdir()
    info = dict(_info(type="btrfs", vg=None, lv=None, subvol="@", device="/dev/vda2"))
    run = FakeRun([(["btrfs", "subvolume", "show"], "snap-9\n")])
    monkeypatch.setattr(helper, "fs_probe", lambda run_fn=None, **kw: info)
    out = helper.fs_verify(PLAN_BTRFS, 21, run, top_base=str(tmp_path))
    assert out["ok"] and "finished an interrupted root switch" in out["warnings"][-1] and (top / "@").is_dir()


def test_probe_btrfs_refuses_when_the_root_was_renamed_away(helper, tmp_path):
    """Live root '@.pre-rollback-20', fstab '@': a merge waits for its reboot (or was interrupted)."""
    top = tmp_path / "ansipatch-top-probe"
    (top / "@.new-20").mkdir(parents=True)  # interrupted: '@' missing
    fstab = tmp_path / "fstab"
    fstab.write_text(BTRFS_FSTAB)
    run = FakeRun([(["findmnt", "-no"], BTRFS_FINDMNT.replace("subvol=/@", "subvol=/@.pre-rollback-20")
                    .replace("[/@]", "[/@.pre-rollback-20]")),
                   (["findmnt", "-rn"], BTRFS_MOUNTS)])
    info = helper.fs_probe(run, str(fstab), str(tmp_path), top_base=str(tmp_path))
    assert not info["supported"] and "waits for its reboot" in info["reason"]
    assert info["warnings"] == ["finished an interrupted root switch: @.new-20 renamed to @"]
    assert ["mount", "-o", "subvolid=5", "/dev/vda2", str(top)] in run.calls


# ---- F-09: nested subvolumes ------------------------------------------------------------------
# btrfs subvolume list -o / on an Ubuntu 24.04 host running docker with the btrfs storage driver
NESTED_LIST = ("ID 262 gen 1450 top level 256 path @/var/lib/docker/btrfs/subvolumes/3b9f0c\n"
               "ID 263 gen 1452 top level 256 path @/var/lib/docker/btrfs/subvolumes/3b9f0c-init\n"
               "ID 270 gen 1460 top level 256 path @/var/lib/machines\n")


def test_probe_btrfs_refuses_nested_subvolumes(helper, tmp_path):
    fstab = tmp_path / "fstab"
    fstab.write_text(BTRFS_FSTAB)
    run = FakeRun([(["findmnt", "-no"], BTRFS_FINDMNT), (["findmnt", "-rn"], BTRFS_MOUNTS),
                   (["btrfs", "subvolume", "list", "-o", "/"], NESTED_LIST)])
    info = helper.fs_probe(run, str(fstab), str(tmp_path))
    assert not info["supported"]
    assert info["reason"] == ("nested subvolumes under the root (@/var/lib/docker/btrfs/subvolumes/3b9f0c, "
                              "@/var/lib/docker/btrfs/subvolumes/3b9f0c-init, @/var/lib/machines): "
                              "a root snapshot would not include them")
    assert ["btrfs", "subvolume", "list", "-o", "/"] in run.calls
    # no nested subvolume (siblings like @home are not listed by -o): supported
    run = FakeRun([(["findmnt", "-no"], BTRFS_FINDMNT), (["findmnt", "-rn"], BTRFS_MOUNTS),
                   (["btrfs", "subvolume", "list", "-o", "/"], "")])
    assert helper.fs_probe(run, str(fstab), str(tmp_path))["supported"]
    failing = FakeRun([(["findmnt", "-no"], BTRFS_FINDMNT), (["findmnt", "-rn"], BTRFS_MOUNTS),
                       (["btrfs", "subvolume", "list"], helper.HelperError("btrfs: not found"))])
    info = helper.fs_probe(failing, str(fstab), str(tmp_path))
    assert not info["supported"] and "cannot list the subvolumes below the btrfs root" in info["reason"]


# ---- F-10: lvremove only AnsiPatch snapshots of the root ---------------------------------------
LVS_FOREIGN = ("  vg0|root|Vwi-aotz--|pool|12884901888|5326766080|\n"
               "  vg0|ansipatch-3|Vwi---tz-k|pool|12884901888|5326766080|root\n"   # ours (thin snapshot of root)
               "  vg0|ansipatch-4|swi-a-s---||1073741824|5326766080|root\n"        # ours (thick snapshot of root)
               "  vg0|ansipatch-5|Vwi---tz-k|pool|12884901888|5326766080|home\n"   # snapshot of another LV
               "  vg0|ansipatch-6|-wi-ao----||1073741824|5326766080|\n"            # an ordinary LV
               "  vg0|ansipatch-7|Vwi-a-tz--|pool|1073741824|5326766080|\n")       # thin LV without origin


def test_lvm_snapshots_only_returns_snapshots_of_the_root(helper):
    run = FakeRun([(["lvs"], LVS_FOREIGN)])
    ours, foreign = helper.lvm_snapshots("vg0", "root", run)
    assert [r["lv_name"] for r in ours] == ["ansipatch-3", "ansipatch-4"]
    assert [r["lv_name"] for r in foreign] == ["ansipatch-5", "ansipatch-6", "ansipatch-7"]


def test_create_and_prune_leave_foreign_lvs_alone(helper):
    run = FakeRun([(["lvs"], LVS_FOREIGN)])
    snap, removed, warnings = helper.fs_snapshot_create(_info(), 12, 4, run)
    removes = [c for c in run.calls if c[0] == "lvremove"]
    assert removes == [["lvremove", "-y", "vg0/ansipatch-3"], ["lvremove", "-y", "vg0/ansipatch-4"]]
    assert removed == ["ansipatch-3", "ansipatch-4"]
    assert warnings == ["LV ansipatch-5 is not an AnsiPatch snapshot of root: left alone",
                        "LV ansipatch-6 is not an AnsiPatch snapshot of root: left alone",
                        "LV ansipatch-7 is not an AnsiPatch snapshot of root: left alone"]
    run = FakeRun([(["lvs"], LVS_FOREIGN)])
    out = helper.fs_prune(_info(), 20, [], run_fn=run)
    assert out["removed"] == [3, 4] and len(out["warnings"]) == 3
    assert not any(c[0] == "lvremove" and c[2] in ("vg0/ansipatch-5", "vg0/ansipatch-6", "vg0/ansipatch-7")
                   for c in run.calls)
    run = FakeRun([(["lvs"], LVS_FOREIGN)])
    assert helper.fs_prune(_info(), 20, [], remove=6, run_fn=run)["removed"] == []  # never by name alone


def test_verify_refuses_an_lv_that_is_not_a_snapshot(helper, monkeypatch):
    monkeypatch.setattr(helper, "fs_probe", lambda run_fn=None, **kw: _info())
    plain = FakeRun([(["lvs"], "  vg0|ansipatch-3|-wi-ao----||1|1|root\n")])
    with pytest.raises(helper.HelperError, match="is not a snapshot"):
        helper.fs_verify(PLAN_LVM, 20, plain)


def test_verify_merged_lvm_waits_for_the_merge(helper):
    answers = iter(["  vg0|ansipatch-3|Swi-a-s---||1|1|root\n  vg0|root|Owi-aos---||1|1|\n",
                    "  vg0|root|Vwi-aotz--|pool|1|1|\n"])
    run = lambda cmd, ok=(0,), timeout=None: (0, next(answers), "")  # noqa: E731
    slept = []
    assert helper.fs_verify_merged(PLAN_LVM, 20, run, sleep=slept.append) == {"ok": True, "warnings": []}
    assert slept == [5]
    stuck = FakeRun([(["lvs"], "  vg0|ansipatch-3|Swi-a-s---||1|1|root\n  vg0|root|Owi-aos---||1|1|\n"),
                     (["dmsetup"], "0 25165824 snapshot-merge 16/2097152 16")])
    out = helper.fs_verify_merged(PLAN_LVM, 20, stuck, sleep=lambda s: None)
    assert "still running after 120s" in out["warnings"][0]
    not_merging = FakeRun([(["lvs"], "  vg0|ansipatch-3|Vwi---tz-k|pool|1|1|root\n  vg0|root|Vwi-aotz--|pool|1|1|\n")])
    with pytest.raises(helper.HelperError, match="NOT reverted"):
        helper.fs_verify_merged(PLAN_LVM, 20, not_merging, sleep=lambda s: None)


def test_verify_merged_btrfs_cleans_up(helper, tmp_path):
    top = tmp_path / "ansipatch-top-20"
    (top / "@").mkdir(parents=True)  # the new root (the system booted from it)
    (top / "@.pre-rollback-20").mkdir(parents=True)
    (top / ".ansipatch" / "snap-9").mkdir(parents=True)
    snap_show = "snap-9\n\tName: \t\t\tsnap-9\n\tUUID: \t\t\t9f1e2d3c-0000-4000-8000-0000000000aa\n"
    run = FakeRun([(["btrfs", "subvolume", "show", "/"], BTRFS_SHOW_ROOT), (["btrfs", "subvolume", "show"], snap_show),
                   (["btrfs", "subvolume", "list"], "")])
    assert helper.fs_verify_merged(PLAN_BTRFS, 20, run, top_base=str(tmp_path))["warnings"] == []
    deleted = [c[3] for c in run.calls if c[:3] == ["btrfs", "subvolume", "delete"]]
    assert deleted == [os.path.join(str(top), "@.pre-rollback-20"), os.path.join(str(top), ".ansipatch", "snap-9")]
    # nested subvolumes in the old root: kept, with a warning
    (top / "@.pre-rollback-20").mkdir(exist_ok=True)
    nested = FakeRun([(["btrfs", "subvolume", "show", "/"], BTRFS_SHOW_ROOT), (["btrfs", "subvolume", "show"], snap_show),
                      (["btrfs", "subvolume", "list"], "ID 270 gen 30 top level 261 path @.pre-rollback-20/var/lib/docker/btrfs/x\n")])
    out = helper.fs_verify_merged(PLAN_BTRFS, 20, nested, top_base=str(tmp_path))
    assert "nested subvolumes" in out["warnings"][0]
    wrong = FakeRun([(["btrfs", "subvolume", "show", "/"], BTRFS_SHOW_ROOT.replace("@", "@old"))])
    with pytest.raises(helper.HelperError, match="root subvolume after the reboot"):
        helper.fs_verify_merged(PLAN_BTRFS, 20, wrong, top_base=str(tmp_path))
    assert helper.parse_subvolume_show(BTRFS_SHOW_ROOT)["parent_uuid"] == "9f1e2d3c-0000-4000-8000-0000000000aa"


# ---- boot-select / boot-reconcile ---------------------------------------------------------------
def test_grub_entry_for_kernel(helper):
    sub = "gnulinux-advanced-/dev/mapper/vg0-root"
    assert helper.grub_entry_for_kernel(GRUB_CFG, "6.8.0-90-generic") == (
        f"{sub}>gnulinux-6.8.0-90-generic-advanced-/dev/mapper/vg0-root")  # not the recovery entry
    # the first (top-level) entry wins for the default kernel
    assert helper.grub_entry_for_kernel(GRUB_CFG, "6.8.0-142-generic") == "gnulinux-simple-/dev/mapper/vg0-root"
    btrfs = GRUB_CFG.replace("/vmlinuz-", "/@/boot/vmlinuz-")  # /boot inside the subvolume
    assert helper.grub_entry_for_kernel(btrfs, "6.8.0-90-generic").endswith("gnulinux-6.8.0-90-generic-advanced-/dev/mapper/vg0-root")
    assert helper.grub_entry_for_kernel(GRUB_CFG, "5.15.0-1-generic") is None


def test_boot_select(helper, tmp_path):
    boot = tmp_path / "boot"
    (boot / "grub").mkdir(parents=True)
    (boot / "vmlinuz-6.8.0-90-generic").write_text("k")
    cfg = boot / "grub" / "grub.cfg"
    cfg.write_text(GRUB_CFG)
    run = FakeRun([])
    assert helper.boot_select("6.8.0-90-generic", False, "6.8.0-142-generic", str(cfg), run, str(boot))["action"] == "none"
    entry = "gnulinux-advanced-/dev/mapper/vg0-root>gnulinux-6.8.0-90-generic-advanced-/dev/mapper/vg0-root"
    out = helper.boot_select("6.8.0-90-generic", True, "6.8.0-142-generic", str(cfg), run, str(boot))
    assert out["action"] == "grub-reboot" and run.calls == [["grub-reboot", entry]]
    # job #101/#103: the checkpoint kernel is RUNNING, but a newer one installed by the patch is the
    # default -> the entry is still selected explicitly
    run = FakeRun([])
    out = helper.boot_select("6.8.0-90-generic", True, "6.8.0-90-generic", str(cfg), run, str(boot))
    assert out["action"] == "grub-reboot" and run.calls == [["grub-reboot", entry]]
    rhel = FakeRun([(["grubby", "--default-kernel"], "/boot/vmlinuz-6.8.0-142-generic\n")])
    out = helper.boot_select("6.8.0-90-generic", True, "6.8.0-142-generic", str(tmp_path / "none.cfg"), rhel, str(boot))
    assert out["action"] == "grubby" and rhel.calls[-1] == ["grubby", "--set-default", os.path.join(str(boot), "vmlinuz-6.8.0-90-generic")]
    no_kernel = helper.boot_select("", True, "6.8.0-142-generic", str(cfg), FakeRun([]), str(boot))
    assert no_kernel["action"] == "none" and "did not record its kernel" in no_kernel["warnings"][0]
    gone = helper.boot_select("6.8.0-80-generic", True, "6.8.0-142-generic", str(cfg), run, str(boot))
    assert gone["action"] == "none" and "no longer in /boot" in gone["warnings"][0]


def test_boot_reconcile_removes_only_orphaned_kernels(helper, tmp_path):
    boot = tmp_path / "boot"
    (boot / "loader" / "entries").mkdir(parents=True)
    new, old, older = "6.8.0-142-generic", "6.8.0-90-generic", "6.8.0-85-generic"
    for v in (new, old, older):
        for pattern in ("vmlinuz-%s", "initrd.img-%s", "config-%s", "System.map-%s"):
            (boot / (pattern % v)).write_text("x")
        (boot / "loader" / "entries" / ("abc123-%s.conf" % v)).write_text("x")
    try:
        os.symlink("vmlinuz-" + new, str(boot / "vmlinuz"))
    except (OSError, NotImplementedError):
        pass
    owned = {old, older}  # the rollback brought the package database back: 142 is no longer installed
    run = lambda cmd, ok=(0,), timeout=None: (0 if any(v in cmd[-1] for v in owned) else 1, "", "")  # noqa: E731
    calls = []

    def tracking(cmd, ok=(0,), timeout=None):
        calls.append(cmd)
        return run(cmd, ok, timeout)

    (boot / "grub").mkdir()
    (boot / "grub" / "grub.cfg").write_text(GRUB_CFG)
    out = helper.boot_reconcile("apt", True, old, running=old, boot_dir=str(boot), run_fn=tracking)
    assert out["removed"] == [new] and out["warnings"] == []
    left = sorted(p.name for p in boot.iterdir() if p.is_file() and not p.is_symlink())
    assert not any(new in n for n in left) and "vmlinuz-" + older in left and "initrd.img-" + old in left
    assert sorted(p.name for p in (boot / "loader" / "entries").iterdir()) == ["abc123-%s.conf" % v for v in (older, old)]
    assert ["update-grub"] in calls and ["dpkg", "-S", os.path.join(str(boot), "vmlinuz-" + new)] in calls
    assert helper.boot_reconcile("apt", False, old, running=old, boot_dir=str(boot), run_fn=tracking)["removed"] == []
    # the running kernel is never removed even when its package is gone; a mismatch is reported
    out = helper.boot_reconcile("dnf", True, old, running=older, boot_dir=str(boot),
                                run_fn=lambda cmd, ok=(0,), timeout=None: (1, "", ""))
    assert older not in out["removed"] and old not in out["removed"] and "running kernel" in out["warnings"][-1]


# ---- reports ------------------------------------------------------------------------------------
def test_checkpoint_marker_carries_the_fs_snapshot(helper, monkeypatch, capsys):
    from app.runner import parse_marker

    monkeypatch.setattr(helper, "run", lambda cmd, ok=(0,), timeout=None: (0, "curl.x86_64\t7.61.1-34.el8_10.18\n", ""))
    record = helper.fs_record(_info(), {"name": "ansipatch-12", "size_bytes": 1}, ["ansipatch-3"], ["w1"])
    monkeypatch.setenv("ANSIPATCH_FS_SNAPSHOT", json.dumps(record))
    assert helper.main(["checkpoint", "--pkg-mgr", "dnf"]) == 0
    marker = parse_marker(capsys.readouterr().out)
    assert marker["fs_snapshot"]["name"] == "ansipatch-12" and "w1" in marker["warnings"]
    stored = normalize_checkpoint(marker, 12)
    assert stored["fs_snapshot"]["name"] == "ansipatch-12" and stored["fs_snapshot"]["boot_separate"] is True
    assert normalize_checkpoint(marker, 13)["fs_snapshot"]["name"] is None  # another job's snapshot name


def test_fs_report_and_scan_prune_marker(helper, monkeypatch, capsys, tmp_path):
    from app.runner import normalize_result, parse_marker

    before = tmp_path / "before.json"
    before.write_text(json.dumps({"curl": ["8.5.0-2ubuntu10.16"]}))
    monkeypatch.setattr(helper, "collect", lambda pkg_mgr, warnings: {"pkg_mgr": pkg_mgr, "updates": []})
    monkeypatch.setattr(helper, "installed", lambda pkg_mgr: {"curl": ["8.5.0-2ubuntu10.15"]})
    assert helper.main(["fs-report", "--pkg-mgr", "apt", "--before", str(before), "--merged", "yes",
                        "--rebooted", "yes"]) == 0
    result = normalize_result(parse_marker(capsys.readouterr().out))
    assert result["method"] == "fs" and result["fs_merged"] and result["rebooted"]
    assert result["changed"] == [{"name": "curl", "from": "8.5.0-2ubuntu10.16", "to": "8.5.0-2ubuntu10.15"}]
    assert helper.main(["fs-report", "--pkg-mgr", "apt", "--dry-run", "yes", "--merged", "yes"]) == 0
    dry = normalize_result(parse_marker(capsys.readouterr().out))
    assert dry["fs_merged"] is False and dry["changed"] == []
    monkeypatch.setenv("ANSIPATCH_FS_PRUNE", json.dumps({"removed": [3, "x"], "warnings": ["w"]}))
    assert helper.main(["scan", "--pkg-mgr", "apt"]) == 0
    scan = normalize_result(parse_marker(capsys.readouterr().out))
    assert scan["fs_removed"] == [3] and "w" in scan["warnings"]


# ---- server: normalisation, preview, runner, API -------------------------------------------------
def test_normalize_fs_snapshot():
    good = {"type": "lvm-thick", "supported": True, "name": "ansipatch-5", "vg": "rl", "lv": "root",
            "boot_separate": True, "running_kernel": "5.14.0-503.el9.x86_64", "size_bytes": 4 * GIB,
            "split_mounts": ["/var", "bad\x00"], "replaced": ["ansipatch-2", "x"]}
    out = normalize_fs_snapshot(good, 5)
    assert out["name"] == "ansipatch-5" and out["split_mounts"] == ["/var"] and out["replaced"] == ["ansipatch-2"]
    assert normalize_fs_snapshot(dict(good, vg="rl; reboot"), 5)["name"] is None  # names go into lvconvert
    assert normalize_fs_snapshot(dict(good, type="zfs"), 5) is None
    assert normalize_fs_snapshot(dict(good, type="btrfs", subvol="@", device="/dev/vda2", name="snap-5"), 5)["name"] == "snap-5"
    assert normalize_fs_snapshot(dict(good, type="btrfs", subvol="../x", device="/dev/vda2", name="snap-5"), 5)["name"] is None


FS_LVM = {"type": "lvm-thin", "supported": True, "name": None, "vg": "vg0", "lv": "root", "pool": "pool",
          "boot_separate": True, "running_kernel": "6.8.0-90-generic", "boot_kernels": ["6.8.0-90-generic"],
          "other_mounts": ["/home"]}


def _fs_job(db, job_fs, name="web1", **kw):
    """Patch job whose checkpoint recorded ``job_fs`` (name filled with the job id when given)."""
    job_id, ids = make_patch_job(db, [{"name": name, "changed": CHANGED, "checkpoint": CHECKPOINT_MARKER}], **kw)
    if job_fs is not None:
        fs = dict(job_fs)
        if fs.get("name") == "auto":
            fs["name"] = f"ansipatch-{job_id}"
        db.execute("UPDATE checkpoints SET fs_snapshot_json = ? WHERE job_id = ?", (json.dumps(fs), job_id))
    return job_id, ids


def test_preview_fs_availability(db):
    j1, ids = _fs_job(db, dict(FS_LVM, name="auto"))
    pv = build_preview(db, j1)
    fs = pv["hosts"][0]["fs"]
    assert fs["available"] and fs["snapshot"] == f"ansipatch-{j1}" and fs["kernel_at_checkpoint"] == "6.8.0-90-generic"
    assert fs["boot_separate"] and fs["other_mounts"] == ["/home"] and pv["eligible_hosts_fs"] == [ids["web1"]]
    assert "NOT reverted" in pv["fs_warning"]
    sel, out = split_hosts(pv, "fs")
    assert [h["host_name"] for h in sel] == ["web1"] and out == []

    # a later patch of the same host took a new snapshot: the old one is gone
    host = db.get_host(ids["web1"])
    j2 = db.create_job("patch", {"dry_run": False}, [host])
    db.save_checkpoint(j2, host["id"], "web1", dict(normalize_checkpoint(CHECKPOINT_MARKER),
                                                    fs_snapshot=dict(FS_LVM, name=f"ansipatch-{j2}")))
    db.finish_job(j2, "success", {})
    db.execute("UPDATE jobs SET status = 'success' WHERE id = ?", (j2,))
    fs = build_preview(db, j1)["hosts"][0]["fs"]
    assert not fs["available"] and fs["reason"] == f"filesystem snapshot replaced by job #{j2}" and fs["replaced_by"] == j2
    sel, out = split_hosts(build_preview(db, j1), "fs")
    assert sel == [] and "replaced by job" in out[0]["error"]
    # used by a rollback -> not again
    cp2 = db.latest_fs_checkpoint(host["id"])
    assert cp2["job_id"] == j2
    db.update_fs_snapshot(cp2["id"], used_at="2026-11-25T10:00:00Z", used_by_job=99)
    assert "already merged by job #99" in build_preview(db, j2)["hosts"][0]["fs"]["reason"]
    assert db.latest_fs_checkpoint(host["id"]) is None


def test_preview_fs_refusals(db):
    j, _ = _fs_job(db, dict(FS_LVM, name=None, reason="LVM: only 0.5 GiB free in VG vg0 - no filesystem snapshot"))
    assert "only 0.5 GiB free" in build_preview(db, j)["hosts"][0]["fs"]["reason"]
    j, _ = _fs_job(db, dict(FS_LVM, name="auto", split_mounts=["/var"]), name="split")
    assert "/var on another volume" in build_preview(db, j)["hosts"][0]["fs"]["reason"]
    j, ids = _fs_job(db, None, name="old")
    assert "predates AnsiPatch 2.6" in build_preview(db, j)["hosts"][0]["fs"]["reason"]
    j, ids = _fs_job(db, dict(FS_LVM, name="auto"), name="busy")
    db.create_job("scan", {}, [db.get_host(ids["busy"])])
    assert "is queued on this host" in build_preview(db, j)["hosts"][0]["fs"]["reason"]


def test_fs_rollback_runner(db, tmp_path):
    from app.runner import EventHub, JobContext, JobRunner, build_extravars

    j, ids = _fs_job(db, dict(FS_LVM, name="auto"))
    cp = db.job_checkpoints(j)["web1"]
    plan = fs_plan(cp)
    assert plan == {"type": "lvm-thin", "vg": "vg0", "lv": "root", "name": f"ansipatch-{j}", "subvol": None,
                    "device": None, "boot_separate": True, "kernel": "6.8.0-90-generic"}
    params = {"source_job_id": j, "hosts": [ids["web1"]], "dry_run": False, "restart_services": True,
              "reboot": "never", "serial": 1, "method": "fs"}
    rb = db.create_job("rollback", params, [db.get_host(ids["web1"])], source_job_id=j)
    ev = build_extravars(db.get_job(rb), {"apt_lock_timeout": 300}, fs_rollback={"web1": plan})
    assert ev["fs_rollback"]["web1"]["name"] == f"ansipatch-{j}" and ev["dry_run"] is False
    assert "rollback_plan" not in ev
    db.mark_job_running(rb)
    runner = JobRunner(db, tmp_path, ROOT / "ansible", EventHub())
    ctx = JobContext(runner, db.get_job(rb), db.job_inventory_hosts(rb))
    marker = {"kind": "rollback", "method": "fs", "fs_merged": True, "pkg_mgr": "apt", "changed": [
        {"name": "curl", "from": "8.5.0-2ubuntu10.16", "to": "8.5.0-2ubuntu10.15"}], "updates": [], "rebooted": True}
    ctx.on_event({"event": "runner_on_ok", "stdout": "ok", "event_data": {
        "host": "web1", "task": "Report result", "res": {"stdout": "ANSIPATCH_RESULT " + json.dumps(marker)}}})
    runner._finalize(rb, ctx, {"runner_status": "successful", "rc": 0})
    row = db.job_hosts(rb)[0]
    assert row["status"] == "changed" and row["result"]["method"] == "fs" and row["result"]["fs_merged"] is True
    assert db.job_checkpoints(j)["web1"]["fs_snapshot"]["used_by_job"] == rb
    assert db.all("SELECT * FROM snapshot_hints WHERE source = 'verified'") == []  # no snapshot.ubuntu.com hints
    # scan prune report marks the snapshot removed
    j2, ids2 = _fs_job(db, dict(FS_LVM, name="auto"), name="web2")
    scan = db.create_job("scan", {"hosts": [ids2["web2"]], "fs_snapshot_remove": j2}, [db.get_host(ids2["web2"])])
    ev = build_extravars(db.get_job(scan), {"apt_lock_timeout": 300}, fs_keep={"web2": [j2]})
    assert ev["fs_snapshot_keep"] == {"web2": [j2]} and ev["fs_snapshot_remove"] == j2
    db.mark_job_running(scan)
    ctx = JobContext(runner, db.get_job(scan), db.job_inventory_hosts(scan))
    ctx.on_event({"event": "runner_on_ok", "stdout": "ok", "event_data": {
        "host": "web2", "task": "Collect pending updates",
        "res": {"stdout": "ANSIPATCH_RESULT " + json.dumps({"kind": "scan", "updates": [], "fs_removed": [j2]})}}})
    assert db.job_checkpoints(j2)["web2"]["fs_snapshot"]["removed_by_job"] == scan
    assert db.fs_snapshot_keep([ids2["web2"]]) == {ids2["web2"]: []}


def test_patch_extravars_fs_settings():
    from app.runner import build_extravars

    job = {"id": 3, "kind": "patch", "params": {"mode": "all"}}
    ev = build_extravars(job, {"apt_lock_timeout": 300, "fs_snapshot": "auto", "fs_snapshot_max_gb": 8})
    assert ev["fs_snapshot"] == "auto" and ev["fs_snapshot_max_gb"] == 8
    assert build_extravars(job, {"apt_lock_timeout": 300, "fs_snapshot": "off"})["fs_snapshot"] == "off"


# ---- API ----------------------------------------------------------------------------------------
@pytest.fixture
def client(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from app.auth import hash_password
    from app.main import create_app, open_db

    monkeypatch.setitem(sys.modules, "ansible_runner", None)
    db = open_db(tmp_path)
    db.create_user("admin", hash_password("pw-123456"), must_change=False)
    db.close()
    with TestClient(create_app(tmp_path)) as c:
        assert c.post("/api/login", json={"username": "admin", "password": "pw-123456"}).status_code == 200
        yield c


HDR = {"X-Requested-With": "ansipatch"}


def test_api_fs_rollback_and_snapshot_removal(client):
    import time

    db = client.app.state.db
    j, ids = _fs_job(db, dict(FS_LVM, name="auto"))
    host_id = ids["web1"]
    host = client.get(f"/api/hosts/{host_id}").json()
    assert host["fs_snapshot"]["name"] == f"ansipatch-{j}" and host["fs_snapshot"]["job_id"] == j
    src = client.get(f"/api/jobs/{j}").json()
    assert src["checkpoints"][0]["fs_snapshot"]["current"] is True
    r = client.post(f"/api/jobs/{j}/rollback", json={"method": "fs", "dry_run": True}, headers=HDR)
    assert r.status_code == 201
    for _ in range(200):
        rb = client.get(f"/api/jobs/{r.json()['id']}").json()
        if rb["status"] not in ("queued", "running"):
            break
        time.sleep(0.02)
    assert rb["params"]["method"] == "fs" and rb["params"]["hosts"] == [host_id]
    assert client.post(f"/api/jobs/{j}/rollback", json={"method": "zfs"}, headers=HDR).status_code == 422

    cp_id = host["fs_snapshot"]["checkpoint_id"]
    assert client.post(f"/api/hosts/{host_id}/fs-snapshot/remove", headers=HDR).status_code == 422  # F-12: body needed
    r = client.post(f"/api/hosts/{host_id}/fs-snapshot/remove", json={"checkpoint_id": cp_id + 1000}, headers=HDR)
    assert r.status_code == 409 and r.json()["detail"].startswith(f"the host's snapshot changed (now job #{j})")
    r = client.post(f"/api/hosts/{host_id}/fs-snapshot/remove", json={"checkpoint_id": cp_id}, headers=HDR)
    assert r.status_code == 201
    scan = client.get(f"/api/jobs/{r.json()['id']}").json()
    assert scan["kind"] == "scan" and scan["params"]["fs_snapshot_remove"] == j
    assert scan["name"].startswith(f"Remove filesystem snapshot of job #{j}")
    assert client.post("/api/hosts/999/fs-snapshot/remove", json={"checkpoint_id": 1}, headers=HDR).status_code == 404
    other, ids2 = _fs_job(db, None, name="plain")
    assert client.post(f"/api/hosts/{ids2['plain']}/fs-snapshot/remove", json={"checkpoint_id": cp_id},
                       headers=HDR).status_code == 404

    # a dry-run-only host cannot be rolled back with fs: explicit host -> 400
    db.update_fs_snapshot(db.job_checkpoints(j)["web1"]["id"], removed_at="2026-11-25T00:00:00Z", removed_by_job=1)
    r = client.post(f"/api/jobs/{j}/rollback", json={"method": "fs", "hosts": [host_id]}, headers=HDR)
    assert r.status_code == 400 and "snapshot was removed" in r.json()["detail"]

    s = client.put("/api/settings", json={"fs_snapshot": "off", "fs_snapshot_max_gb": 16}, headers=HDR).json()
    assert (s["fs_snapshot"], s["fs_snapshot_max_gb"]) == ("off", 16)
    assert client.put("/api/settings", json={"fs_snapshot_max_gb": 65}, headers=HDR).status_code == 422
    assert client.put("/api/settings", json={"fs_snapshot": "always"}, headers=HDR).status_code == 422


def test_playbooks_fs():
    yaml = pytest.importorskip("yaml")

    def flat(tasks):
        out = []
        for t in tasks or []:
            out.append(t)
            out.extend(flat(t.get("block")))
        return out

    patch = [t.get("name") for t in flat(yaml.safe_load((ROOT / "ansible" / "patch.yml").read_text())[0]["tasks"])]
    assert (patch.index("Fetch /etc archive to the AnsiPatch server")
            < patch.index("Snapshot the root filesystem (LVM / btrfs)")
            < patch.index("Record checkpoint (package manifest, kernels, snapshot timestamp)")
            < patch.index("Upgrade all packages (apt dist-upgrade)"))
    snap = next(t for t in flat(yaml.safe_load((ROOT / "ansible" / "patch.yml").read_text())[0]["tasks"])
                if t.get("name") == "Snapshot the root filesystem (LVM / btrfs)")
    assert snap["failed_when"] is False and "not dry_run" in snap["ansible.builtin.command"]["argv"][3]
    scan = [t.get("name") for t in flat(yaml.safe_load((ROOT / "ansible" / "scan.yml").read_text())[0]["tasks"])]
    assert scan.index("Remove filesystem snapshots AnsiPatch no longer needs") < scan.index("Collect pending updates")
    play = yaml.safe_load((ROOT / "ansible" / "rollback-fs.yml").read_text())[0]
    names = [t.get("name") for t in flat(play["tasks"])]
    order = ["Verify the snapshot", "Record the installed packages before the rollback",
             "Select the checkpoint kernel for the next boot (separate /boot)", "Merge the snapshot (takes effect at the reboot)",
             "Reboot into the snapshot", "Upload AnsiPatch helper again", "Verify that the root is the snapshot (and clean up)",
             "Remove kernels whose package went away with the rollback (separate /boot)",
             "Refresh installed package inventory", "Report result"]
    assert [names.index(n) for n in order] == sorted(names.index(n) for n in order)
    merge_block = next(t for t in flat(play["tasks"]) if t.get("name") == "Merge the snapshot and reboot")
    assert merge_block["when"] == "not dry_run | bool"  # a dry run only verifies
    assert play["vars"]["ansipatch_dir"] == "/var/lib/ansipatch/jobs/{{ ansipatch_job_id }}"


# lab-rocky-lvm (Rocky 9.9): /boot as listed by root, the rescue kernel belongs to no package
ROCKY_BOOT = ["config-{v}", "initramfs-{v}.img", "initramfs-{v}kdump.img", "symvers-{v}.gz", "System.map-{v}",
              "vmlinuz-{v}", ".vmlinuz-{v}.hmac"]
RESCUE = "0-rescue-4cdc523b4bca48eebf814ca33be4c12b"


def test_boot_reconcile_keeps_the_rhel_rescue_kernel(helper, tmp_path):
    boot = tmp_path / "boot"
    entries = boot / "loader" / "entries"
    entries.mkdir(parents=True)
    (boot / "grub2").mkdir()
    new, old = "5.14.0-741.22.1.el9_9.x86_64", "5.14.0-741.18.1.el9_9.x86_64"
    for v in (new, old):
        for pattern in ROCKY_BOOT:
            (boot / pattern.format(v=v)).write_text("x")
        (entries / f"4cdc523b4bca48eebf814ca33be4c12b-{v}.conf").write_text("x")
    (boot / f"vmlinuz-{RESCUE}").write_text("x")
    (boot / f"initramfs-{RESCUE}.img").write_text("x")
    (entries / "4cdc523b4bca48eebf814ca33be4c12b-0-rescue.conf").write_text("x")
    calls = []

    def rpm(cmd, ok=(0,), timeout=None):  # only the checkpoint kernel is in the rpm database again
        calls.append(cmd)
        return (0 if old in cmd[-1] else 1), "", ""

    owned_rescue = helper.boot_orphans(str(boot), lambda v: False, set())
    assert RESCUE not in owned_rescue and sorted(owned_rescue) == sorted([new, old])
    out = helper.boot_reconcile("dnf", True, old, running=old, boot_dir=str(boot), run_fn=rpm)
    assert out["removed"] == [new] and out["warnings"] == []
    left = sorted(p.name for p in boot.iterdir() if p.is_file())
    assert f"vmlinuz-{RESCUE}" in left and f"initramfs-{RESCUE}.img" in left
    assert not any(new in n for n in left) and f"initramfs-{old}kdump.img" in left
    assert sorted(p.name for p in entries.iterdir()) == ["4cdc523b4bca48eebf814ca33be4c12b-0-rescue.conf",
                                                          f"4cdc523b4bca48eebf814ca33be4c12b-{old}.conf"]
    assert not any(RESCUE in " ".join(c) for c in calls)  # never even asked about the rescue kernel
    assert ["update-grub"] not in calls  # BLS: nothing to regenerate


def test_probe_rocky_thick_root(helper, tmp_path):
    info, _ = _probe(helper, tmp_path,
                     "/dev/mapper/rocky-lvroot xfs    rw,relatime,seclabel,attr2,inode64,logbufs=8,logbsize=32k,noquota\n",
                     "/dev/rocky/lvroot / xfs defaults 0 1\n",
                     "/ /dev/mapper/rocky-lvroot xfs\n/boot /dev/vda3 xfs\n/efi /dev/vda2 vfat\n/boot/efi /dev/vda2 vfat\n",
                     "  rocky|lvroot|-wi-ao----||9437184000|138412032|\n")
    assert info["supported"] and info["type"] == "lvm-thick" and (info["vg"], info["lv"]) == ("rocky", "lvroot")
    assert info["boot_separate"] and info["other_mounts"] == [] and info["vg_free"] == 138412032
    snap, _, warnings = helper.fs_snapshot_create(info, 5, 4, lambda *a, **k: (0, "", ""))
    assert snap is None and "only 0.1 GiB free in VG rocky" in warnings[0]  # before the PV was grown


# lab-rocky-lvm job #103: patch #95 installed kernel-core 741.28.1 without a reboot, 741.22.1 (the
# checkpoint kernel) still running, grubby default = 741.28.1
ROCKY_RUNNING = "5.14.0-741.22.1.el9_9.x86_64"
ROCKY_NEW = "5.14.0-741.28.1.el9_9.x86_64"


def test_boot_select_rhel_running_checkpoint_kernel_but_newer_default(helper, tmp_path):
    boot = tmp_path / "boot"
    boot.mkdir()
    for v in (ROCKY_RUNNING, ROCKY_NEW):
        (boot / f"vmlinuz-{v}").write_text("k")
    image = os.path.join(str(boot), f"vmlinuz-{ROCKY_RUNNING}")
    default_new = FakeRun([(["grubby", "--default-kernel"], os.path.join(str(boot), f"vmlinuz-{ROCKY_NEW}") + "\n")])
    out = helper.boot_select(ROCKY_RUNNING, True, ROCKY_RUNNING, str(tmp_path / "no-grub.cfg"), default_new, str(boot))
    assert out["action"] == "grubby" and default_new.calls == [["grubby", "--default-kernel"], ["grubby", "--set-default", image]]
    already = FakeRun([(["grubby", "--default-kernel"], image + "\n")])
    out = helper.boot_select(ROCKY_RUNNING, True, ROCKY_RUNNING, str(tmp_path / "no-grub.cfg"), already, str(boot))
    assert out == {"action": "none", "detail": f"default kernel already {ROCKY_RUNNING}", "warnings": []}
    assert already.calls == [["grubby", "--default-kernel"]]
    # grubby --default-kernel failing: set it anyway
    broken = FakeRun([(["grubby", "--default-kernel"], helper.HelperError("rc=1"))])
    assert helper.boot_select(ROCKY_RUNNING, True, ROCKY_RUNNING, str(tmp_path / "no-grub.cfg"), broken,
                              str(boot))["action"] == "grubby"


def test_rollback_fs_records_boot_warnings_before_the_reboot():
    yaml = pytest.importorskip("yaml")
    play = yaml.safe_load((ROOT / "ansible" / "rollback-fs.yml").read_text())[0]
    merge = next(t for t in play["tasks"][0]["block"] if t.get("name") == "Merge the snapshot and reboot")
    names = [t["name"] for t in merge["block"]]
    assert (names.index("Select the checkpoint kernel for the next boot (separate /boot)")
            < names.index("Record the kernel selection warnings") < names.index("Show the kernel selection warnings")
            < names.index("Merge the snapshot (takes effect at the reboot)") < names.index("Reboot into the snapshot"))
    later = next(t for t in merge["block"] if t["name"] == "Record filesystem rollback warnings")
    assert "ansipatch_fs_boot" not in later["ansible.builtin.set_fact"]["ansipatch_fs_warnings"]  # not twice


def test_rollback_fs_removes_the_source_helper_dir(db):
    from app.runner import build_extravars

    yaml = pytest.importorskip("yaml")
    play = yaml.safe_load((ROOT / "ansible" / "rollback-fs.yml").read_text())[0]
    merge = next(t for t in play["tasks"][0]["block"] if t.get("name") == "Merge the snapshot and reboot")
    names = [t["name"] for t in merge["block"]]
    task = next(t for t in merge["block"] if t["name"] == "Remove the patch job's helper directory restored with the snapshot")
    assert names.index("Reboot into the snapshot") < names.index("Verify that the root is the snapshot (and clean up)") \
        < names.index(task["name"])
    assert task["ansible.builtin.file"] == {"path": "{{ item }}", "state": "absent"}
    assert task["loop"] == ["/var/lib/ansipatch/jobs/{{ fs_source_job_id | int }}",
                            "/var/tmp/ansipatch-{{ fs_source_job_id | int }}"]  # snapshot taken by 2.6
    assert task["when"] == "fs_source_job_id | int > 0" and play["vars"]["fs_source_job_id"] == 0
    ev = build_extravars({"id": 103, "kind": "rollback", "source_job_id": 95, "params": {"method": "fs"}},
                         {"apt_lock_timeout": 300}, fs_rollback={})
    assert ev["fs_source_job_id"] == 95


def test_verify_refuses_btrfs_rollback_when_nested_subvolumes_appeared(helper, monkeypatch, tmp_path):
    """F-09: subvolumes created below the root after the snapshot would vanish: refuse before the merge."""
    reason = "nested subvolumes under the root (@/var/lib/machines): a root snapshot would not include them"
    monkeypatch.setattr(helper, "fs_probe", lambda run_fn=None, **kw: _info(
        type="btrfs", vg=None, lv=None, subvol="@", device="/dev/vda2", supported=False, reason=reason))
    run = FakeRun([])
    with pytest.raises(helper.HelperError, match="a rollback would lose them"):
        helper.fs_verify(PLAN_BTRFS, 22, run, top_base=str(tmp_path))
    assert run.calls == []  # nothing mounted, nothing changed


# ---- 2.7 review F-33: why there is no snapshot -----------------------------------------------------
def test_fs_record_reason_when_no_snapshot_was_taken(helper):
    low = "LVM: only 0.5 GiB free in VG vg0 - no filesystem snapshot (the patch runs anyway)"
    record = helper.fs_record(_info(type="lvm-thick"), None, [], [low])
    assert record["reason"] == low and record["warnings"] == [low]
    assert helper.fs_record(_info(), None, [], [])["reason"] is None  # off (probe only): no reason
    assert helper.fs_record(_info(supported=False, reason="no LVM"), None, [], ["x"])["reason"] == "no LVM"


def test_normalize_fs_snapshot_keeps_reason_and_warnings():
    raw = dict(FS_LVM, warnings=["filesystem snapshot failed: lvcreate: Insufficient free space", "", 5])
    out = normalize_fs_snapshot(raw, 7)
    assert out["warnings"] == ["filesystem snapshot failed: lvcreate: Insufficient free space", "5"]
    assert out["reason"] == out["warnings"][0]  # an older helper without reason: the warning explains it


def test_preview_and_log_show_the_stored_reason(db, tmp_path):
    from app.runner import EventHub, JobContext, JobRunner

    failed = "filesystem snapshot failed: lvcreate: Insufficient free space"
    j1, ids = _fs_job(db, dict(FS_LVM, name=None, reason=failed, warnings=[failed]))
    fs = build_preview(db, j1)["hosts"][0]["fs"]
    assert fs["available"] is False and fs["reason"] == failed  # not "off or this was a dry run"

    host = db.get_host(ids["web1"])
    job_id = db.create_job("patch", {"dry_run": False}, [host])
    db.mark_job_running(job_id)
    runner = JobRunner(db, tmp_path, ROOT / "ansible", EventHub())
    ctx = JobContext(runner, db.get_job(job_id), db.job_inventory_hosts(job_id))
    marker = dict(CHECKPOINT_MARKER, warnings=[failed], fs_snapshot=dict(FS_LVM, name=None, reason=failed,
                                                                          warnings=[failed]))
    ctx.on_event({"event": "runner_on_ok", "stdout": "ok: [web1]", "event_data": {
        "host": "web1", "task": "Record checkpoint", "res": {"stdout": "ANSIPATCH_RESULT " + json.dumps(marker)}}})
    lines = [e["stdout"] for e in db.list_events(job_id)]
    assert any(f"no filesystem snapshot ({failed})" in line for line in lines)
    assert any(line == f"[web1] checkpoint warning: {failed}" for line in lines)
    stored = db.job_checkpoints(job_id)["web1"]["fs_snapshot"]
    assert stored["reason"] == failed and stored["warnings"] == [failed]


# ---- 2.7: UI test UM-8 + known cosmetic issues (API shows what really happened) ----------------------
def _fs_rollback_ctx(db, tmp_path, dry_run):
    from app.runner import EventHub, JobContext, JobRunner

    j, ids = _fs_job(db, dict(FS_LVM, name="auto"))
    params = {"source_job_id": j, "hosts": [ids["web1"]], "dry_run": dry_run, "restart_services": True,
              "reboot": "never", "serial": 1, "method": "fs"}
    rb = db.create_job("rollback", params, [db.get_host(ids["web1"])], source_job_id=j)
    db.mark_job_running(rb)
    runner = JobRunner(db, tmp_path, ROOT / "ansible", EventHub())
    return j, rb, JobContext(runner, db.get_job(rb), db.job_inventory_hosts(rb))


@pytest.mark.parametrize("dry_run, expected", [
    (True, {"would_merge": True, "merged": False, "rebooted": False}),
    (False, {"would_merge": False, "merged": True, "rebooted": True}),
])
def test_fs_rollback_result_says_what_was_verified(db, tmp_path, dry_run, expected):
    j, rb, ctx = _fs_rollback_ctx(db, tmp_path, dry_run)
    marker = {"kind": "rollback", "method": "fs", "fs_merged": not dry_run, "dry_run": dry_run, "pkg_mgr": "apt",
              "changed": [], "updates": [], "rebooted": not dry_run}
    ctx.on_event({"event": "runner_on_ok", "stdout": "ok", "event_data": {
        "host": "web1", "task": "Report result", "res": {"stdout": "ANSIPATCH_RESULT " + json.dumps(marker)}}})
    fs = db.job_hosts(rb)[0]["result"]["fs_verified"]
    assert fs == dict(expected, snapshot=f"vg0/ansipatch-{j}", type="lvm-thin")
    line = [e["stdout"] for e in db.list_events(rb) if e["event_type"] == "ansipatch_result"][0]
    if dry_run:
        assert line == f"[web1] rollback: snapshot vg0/ansipatch-{j} verified – would merge and reboot (dry run)"
    else:
        assert line == f"[web1] rollback: snapshot vg0/ansipatch-{j} merged and rebooted"
    assert "packages" not in line


def test_job_api_shows_snapshots_used_fs_removed_and_real_changes(db, tmp_path):
    from app.runner import EventHub, JobContext, JobRunner

    host_id = __import__("conftest").add_host(db, "u1")
    runner = JobRunner(db, tmp_path, ROOT / "ansible", EventHub())
    # rollback (apt): the snapshot that served each version
    rb = db.create_job("rollback", {"dry_run": False}, [db.get_host(host_id)])
    db.mark_job_running(rb)
    ctx = JobContext(runner, db.get_job(rb), db.job_inventory_hosts(rb))
    ok = {"kind": "rollback", "pkg_mgr": "apt", "updates": [], "changed": [{"name": "curl", "from": "2", "to": "1"}],
          "snapshots_used": {"curl": "20251001T062640Z"}}
    ctx.on_event({"event": "runner_on_ok", "stdout": "ok", "event_data": {
        "host": "u1", "task": "Report", "res": {"stdout": "ANSIPATCH_RESULT " + json.dumps(ok)}}})
    assert db.job_hosts(rb)[0]["result"]["snapshots_used"] == {"curl": "20251001T062640Z"}
    # a failed DRY RUN changed nothing - an older helper reported its plan as "changed"
    dry = db.create_job("rollback", {"dry_run": True}, [db.get_host(host_id)])
    db.mark_job_running(dry)
    ctx = JobContext(runner, db.get_job(dry), db.job_inventory_hosts(dry))
    failed = dict(ok, dry_run=True, failed=True)
    ctx.on_event({"event": "runner_on_ok", "stdout": "ok", "event_data": {
        "host": "u1", "task": "Report state after failure", "res": {"stdout": "ANSIPATCH_RESULT " + json.dumps(failed)}}})
    assert db.job_hosts(dry)[0]["changed_pkgs"] == []
    # scan: the prune's removed snapshots
    scan = db.create_job("scan", {}, [db.get_host(host_id)])
    db.mark_job_running(scan)
    ctx = JobContext(runner, db.get_job(scan), db.job_inventory_hosts(scan))
    ctx.on_event({"event": "runner_on_ok", "stdout": "ok", "event_data": {
        "host": "u1", "task": "Collect", "res": {"stdout": "ANSIPATCH_RESULT " + json.dumps(
            {"kind": "scan", "updates": [], "fs_removed": [7]})}}})
    assert db.job_hosts(scan)[0]["result"]["fs_removed"] == [7]


def test_helper_failed_dry_run_reports_no_change(helper, monkeypatch, capsys, tmp_path):
    from app.runner import parse_marker

    state = tmp_path / "state.json"
    state.write_text(json.dumps({"kind": "rollback", "installed": {"curl": ["2"]}, "warnings": [],
                                 "actions": [{"name": "curl", "version": "1", "current": "2"}]}))
    monkeypatch.setattr(helper, "collect", lambda pkg_mgr, warnings: {"pkg_mgr": pkg_mgr, "updates": []})
    monkeypatch.setattr(helper, "installed", lambda pkg_mgr: {"curl": ["2"]})
    assert helper.main(["report", "--pkg-mgr", "apt", "--kind", "rollback", "--state", str(state),
                        "--dry-run", "yes", "--failed", "yes"]) == 0
    assert parse_marker(capsys.readouterr().out)["changed"] == []
    assert helper.main(["report", "--pkg-mgr", "apt", "--kind", "rollback", "--state", str(state),
                        "--dry-run", "yes"]) == 0  # a dry run that worked still lists what it would do
    assert parse_marker(capsys.readouterr().out)["changed"] == [{"name": "curl", "from": "2", "to": "1"}]
