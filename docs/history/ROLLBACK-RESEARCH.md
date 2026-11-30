> **Lịch sử:** nghiên cứu 16/11/2026, đã bị thay thế (snapshot theo từng gói từ 2.2/2.3, rollback dnf và filesystem từ 2.6; dpkg-repack và nút gỡ kernel không làm) — hành vi hiện tại: [ARCHITECTURE.md](../ARCHITECTURE.md) §6.

# Nghiên cứu rollback bản vá (không dùng snapshot volume OpenStack)

**Ngày:** 2026-11-16 · **Phạm vi:** Ubuntu/Debian (lab `.91–.97` Ubuntu 24.04) + nhìn sang dnf. Đã test thực nghiệm trên `.97`.

## Kết luận

**Hướng khả thi nhất cho lab hiện tại: rollback mức package bằng `snapshot.ubuntu.com` (archive chính thức của Canonical theo timestamp) + checkpoint manifest trước khi patch.** Đã verify thực tế trên `.97`: apt 2.8.3 hỗ trợ, service vào được qua proxy FPT, và snapshot 01/10/2026 trả về đúng version `curl 8.5.0-2ubuntu10.15` đang cài — tức là mọi version cũ đều tải lại được dù mirror hiện tại đã xóa.

Filesystem snapshot (cách duy nhất rollback "trọn vẹn") **bị loại bởi hạ tầng hiện tại**: cả 7 node là ext4 thẳng trên `vda1`, không LVM, không btrfs — muốn dùng phải re-provision. Các tool enterprise cũng không làm tốt hơn: SUSE Manager **không có** rollback package (patch bị retract phải zypper tay); BigFix rollback bằng btrfs snapshot và tự ghi nhận không rollback được bootloader/kernel.

## 1. Hiện trạng đo trên lab (16/11)

| Mục | Giá trị đo |
|---|---|
| Filesystem | ext4 trực tiếp `/dev/vda1`, không LVM/btrfs/ZFS (lsblk + vgs trống) |
| apt | 2.8.3 (noble) — đủ `--snapshot`, `--update --snapshot`, Deb822 `Snapshot:` |
| snapshot.ubuntu.com qua proxy FPT | HTTP 200 |
| Test `apt update --snapshot 20261001T000000Z` | OK, index trỏ về `https://snapshot.ubuntu.com/ubuntu/20261001T000000Z` |
| `apt policy curl -S <ts>` | Trả đúng version lịch sử; `apt update` thường khôi phục index (87 gói upgradable trở lại) |
| Cache cục bộ | `/var/cache/apt/archives` đang giữ 79 `.deb` — nguồn downgrade offline phụ |

## 2. So sánh các hướng

| Hướng | Cơ chế | Ưu | Nhược | Khả thi lab |
|---|---|---|---|---|
| **A. apt downgrade qua snapshot.ubuntu.com** ✅ | Checkpoint = `dpkg -l` manifest + timestamp UTC trước patch. Rollback = `apt update --snapshot <ts>` rồi `apt install --allow-downgrades pkg=ver…` cho các gói đã đổi | Chính chủ Canonical, không tốn disk host, lấy được MỌI version sau 03/2023, giữ ≥2 năm; dependency resolver vẫn làm việc nhất quán trong khung snapshot | Cần mạng (qua proxy); không hoàn tác maintainer script/data migration; chỉ Ubuntu ≥20.04 updated | **Cao** — đã test |
| B. dpkg-repack trước khi patch | Đóng gói lại `.deb` từ bản đang cài → repo local → cài lại khi cần | Offline hoàn toàn | Bẫy conffile: file config đã sửa bị đóng vào gói nhưng dpkg không biết là "modified" → lần upgrade sau **ghi đè im lặng**; chậm (repack từng gói); gói repack không có chữ ký | Trung bình — chỉ đáng làm nếu mất mạng là rủi ro thật |
| C1. LVM-thin / btrfs / ZFS snapshot | Snapshot FS trước patch, revert khi hỏng | Rollback trọn vẹn cả maintainer script | **Phải re-provision 7 node** (đổi layout disk); btrfs+snapper là mô hình SUSE | Thấp hiện tại — ghi nhận cho lần build lab mới |
| C2. Timeshift rsync mode | rsync system vào thư mục backup, restore khi hỏng | Chạy được trên ext4 | Không atomic, tốn disk (node chỉ còn ~15G), restore chậm, không thiết kế cho server | Thấp |
| D. `dnf history undo <id>` | Transaction history của dnf | Có sẵn, 1 lệnh | Chỉ RHEL-family; vẫn cần version cũ còn trên repo (RHEL không có snapshot archive công khai như Ubuntu) | Dùng khi AnsiPatch quản node dnf |
| E. Tham chiếu enterprise | SUSE Manager: **không có rollback**; BigFix: btrfs snapshot, tự nhận không rollback được kernel/bootloader | — | — | Khẳng định A là chuẩn thực tế |

## 3. Rollback mức package KHÔNG hoàn tác được gì (phải hiển thị rõ trên UI)

1. **Maintainer scripts** (postinst/postrm): tạo user, enable service, migrate dữ liệu — hạ version không chạy ngược các bước này.
2. **Database schema migration** (vd PostgreSQL của NetBox trên `.91`): hạ binary nhưng schema đã nâng → có thể hỏng nặng hơn. Gói dạng này nên nằm trong **danh sách loại trừ rollback**.
3. **Conffiles**: upgrade tạo `.dpkg-old`/`.dpkg-dist`; downgrade không tự trả `/etc` về trước. → checkpoint phải kèm **tar `/etc`** (vài MB) để đối chiếu/khôi phục tay.
4. **Kernel**: không cần "hạ" — Ubuntu cài kernel mới **song song**, kernel cũ vẫn còn trong GRUB. Rollback kernel = boot lại kernel cũ (hoặc gỡ gói kernel mới), không phải downgrade.
5. **Trạng thái service**: gói nâng xong restart service; hạ xong cũng phải restart lại — tool phải tự làm.

## 4. Thiết kế đề xuất: AnsiPatch v2 "Checkpoint & Rollback"

**Trước mỗi patch job (tự động, không cần user tick):**
- Lưu **checkpoint** per host về server: `dpkg-query -W -f '${Package}=${Version}\n'` (manifest đầy đủ), timestamp UTC làm snapshot ID, `tar czf` của `/etc` (kéo về server, ~5–10 MB/host), danh sách kernel đang cài + kernel đang boot.
- Bảng mới `checkpoints(id, job_id, host_id, ts_snapshot, manifest, etc_archive_path, kernels)`.

**Nút Rollback trên trang patch job (per host hoặc cả job):**
1. Diff manifest checkpoint ↔ `dpkg -l` hiện tại → danh sách `pkg=old_version` (chỉ các gói job đó đã đổi, trừ danh sách loại trừ: `postgresql*`, `mysql*`… cấu hình được).
2. **Preview bắt buộc** (giống dry-run): hiện danh sách sẽ hạ + cảnh báo mục 3 ở trên; gói có schema migration bị gắn badge đỏ.
3. Thực thi: `apt update --snapshot <ts>` → `apt-get install --allow-downgrades -y pkg=ver…` → `apt update` thường để trả index → restart các service liên quan → chạy lại scan để cập nhật dashboard.
4. Kernel: không đụng mặc định; nút riêng "remove new kernel" nếu user muốn.
5. Ghi kết quả rollback thành job loại mới `rollback`, link ngược về patch job gốc.

**Fallback offline (tùy chọn, tắt mặc định):** bật `dpkg-repack` các gói sắp nâng vào `/var/lib/ansipatch/rollback/<job>/` trên host trước khi patch — chấp nhận bẫy conffile, chỉ dành cho môi trường không ra được snapshot.ubuntu.com.

**Giới hạn công bố:** rollback là "hạ version các gói đã nâng", không phải time machine. Với gói stateful (DB) khuyến cáo dùng backup ứng dụng; với thay đổi sâu chỉ fs snapshot mới cứu được (cần lab layout mới — LVM-thin, ghi nhận cho v3/lab rebuild).

## 5. Nguồn

- [snapshot.ubuntu.com](https://snapshot.ubuntu.com/) — syntax, hỗ trợ 20.04/22.04 updated + ≥23.10, giữ ≥2 năm
- [Debian: rollback 1 gói không sập domino](https://cr0x.net/en/debian-apt-rollback-one-package/) · [dpkg-repack man](https://manpages.debian.org/unstable/dpkg-repack/dpkg-repack.1.en.html) · [DpkgConffileHandling](https://wiki.debian.org/DpkgConffileHandling) · [Ubuntu maintainer script failures](https://wiki.ubuntu.com/DealWithMaintainerScriptFailures)
- [Downgrade trên Ubuntu + snapshot service](https://oneuptime.com/blog/post/2026-03-02-how-to-downgrade-a-broken-package-update-on-ubuntu/view) · [Launchpad giữ version cũ](https://github.com/oneuptime/blog/tree/master/posts/2026-03-02-how-to-downgrade-a-broken-package-update-on-ubuntu)
- [SUSE Manager patch management (không rollback retracted)](https://documentation.suse.com/suma/5.0/en/suse-manager/administration/patch-management.html) · [BigFix btrfs rollback limitations](https://help.hcl-software.com/bigfix/9.5/patch/Patch/Patch_SUSE/t_rolling_back_a_snapshot.html)
