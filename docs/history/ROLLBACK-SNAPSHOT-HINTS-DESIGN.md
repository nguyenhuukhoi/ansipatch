> **Lịch sử:** thiết kế 2.3.0, đã làm ở 2.3.0 (dò lùi snapshot thêm ở 2.5.0) — hành vi hiện tại: [ARCHITECTURE.md](../ARCHITECTURE.md) §6, [DATABASE.md](../DATABASE.md) §5.

# Thiết kế v2.3: chọn snapshot cho rollback bằng "gợi ý đã kiểm chứng" (sửa P1 của REVIEW-20261125)

**Ngày:** 2026-11-25 · **Thiết kế:** Fable 5.1 · **Triển khai:** Opus · **Trạng thái:** user đã duyệt làm ("làm hết theo thứ tự").

## 1. Vấn đề

`app/rollback.py::assign_snapshots` chọn snapshot ID của mỗi gói = **thời điểm bản cũ được unpack** (mtime `/var/lib/dpkg/info/<pkg>.list`, gom theo lần chạy apt). Giả định ngầm: lúc đó pocket `-updates` còn liệt kê bản ấy. Sai khi bản cũ được cài **sau** khi đã bị bản mới hơn thay thế trong archive — điển hình là bản được cài lại bởi một lần **rollback trước** (lab: job #27/#28 fail; openssl 3.0.13-0ubuntu3.15 được rollback #14 cài lúc 17/11 01:01Z, còn index `-updates` lúc đó đã chỉ có 3.16), downgrade tay, cài từ cache.

Đo thật (25/11): Launchpad `getPublishedBinaries(openssl, 3.0.13-0ubuntu3.15, noble/amd64)` → pocket Updates published `2026-08-25T19:07Z`, superseded `2026-09-29T19:40Z`; snapshot `20260926T125410Z` (job #14) có 3.15, `20261001T000000Z` chỉ còn 3.16.

## 2. Nguồn mốc snapshot, theo thứ tự ưu tiên

Với mỗi item `downgrade`/`reinstall` (name, version = `to`) của một host có `codename` + `arch` (từ checkpoint):

| Ưu tiên | Nguồn | Ý nghĩa | Độ tin cậy |
|---|---|---|---|
| 1 | **verified** | snapshot mà một rollback (thật `changed`, hoặc dry-run `ok` — dry-run đã tải được `.deb`) đã dùng thành công cho đúng (name, version, codename, arch) — trên **bất kỳ** host nào | chắc chắn tồn tại |
| 2 | **launchpad** | từ Launchpad API: entry pocket `Updates` (ưu tiên) hoặc `Security`: snapshot = `date_superseded − 1h` nếu đã superseded và cửa sổ ≥ 2h; cửa sổ < 2h → điểm giữa; chưa superseded → `min(now, ts_checkpoint)`; pocket `Release` → không cần (stanza mới nhất đã có pocket release) → dùng nguồn 3 | cao, cần mạng |
| 3 | **install-time** (logic hiện có) | cluster-start của mtime `.list`; **lấy mốc sớm nhất** từng ghi nhận cho (name, version, codename, arch) qua mọi checkpoint đã lưu (không chỉ checkpoint của job này) | đúng khi bản cũ cài từ mirror lúc còn mới |

Mọi mốc đều kẹp trong `[2023-03-01, ts_checkpoint]`.

## 3. Lưu trữ: bảng `snapshot_hints`

```sql
CREATE TABLE IF NOT EXISTS snapshot_hints (
    id         INTEGER PRIMARY KEY,
    name       TEXT NOT NULL,          -- tên gói như trong manifest (kể cả :arch nếu có)
    version    TEXT NOT NULL,
    codename   TEXT NOT NULL,          -- noble, jammy ...
    arch       TEXT NOT NULL,          -- amd64, i386
    snapshot   TEXT NOT NULL,          -- YYYYMMDDTHHMMSSZ
    source     TEXT NOT NULL CHECK (source IN ('verified', 'launchpad', 'install-time')),
    seen_at    TEXT NOT NULL,
    UNIQUE (name, version, codename, arch)
);
```

Quy tắc upsert (một hàm `db.upsert_snapshot_hint(name, version, codename, arch, snapshot, source)`):
- `verified` ghi đè mọi nguồn khác; giữa hai `verified` giữ cái mới nhất.
- `launchpad` ghi đè `install-time`, không ghi đè `verified`.
- `install-time` chỉ ghi khi chưa có hàng, hoặc hàng hiện có cũng là `install-time` và snapshot mới **sớm hơn**.

Ai ghi:
- `JobContext._checkpoint` (sau `save_checkpoint`): chạy clustering trên **toàn bộ** `install_times` của checkpoint (dùng lại `assign_snapshots` logic tách thành hàm thuần `cluster_starts(install_times)`), upsert `install-time` cho từng `name=version` trong manifest. Chỉ khi checkpoint có `codename` và `arch`. (Một lần `executemany` trong 1 transaction; ~700 dòng/host, UNIQUE giữ bảng nhỏ.)
- Rollback: khi host kết thúc `changed` (thật) hoặc `ok` (dry-run thành công) → upsert `verified` cho các item actionable trong `plan_json` của host đó (snapshot = `item.snapshot`).
- Launchpad: khi tra cứu thành công → upsert `launchpad`.
- **Backfill khi khởi động** (migration v5, idempotent): duyệt mọi `checkpoints` + mọi `job_hosts` của rollback có status `changed`/`ok` → upsert như trên. Nhờ vậy lab sửa được ngay sau deploy (openssl 3.15 ← checkpoint #1/#2 26/09 và plan #14).

`PRAGMA user_version` = 5 sau migration này (và các bản sau tăng tiếp) để tài liệu đúng.

## 4. Launchpad lookup

- Module mới `app/launchpad.py` (stdlib `urllib.request`, honor `HTTPS_PROXY`/`https_proxy` của tiến trình; timeout 8 s/request).
- URL: `https://api.launchpad.net/1.0/ubuntu/+archive/primary?ws.op=getPublishedBinaries&binary_name=<name không :arch>&version=<version>&exact_match=true&distro_arch_series=https://api.launchpad.net/1.0/ubuntu/<codename>/<arch>` → `entries[]` với `pocket`, `status`, `date_published`, `date_superseded`.
- Gọi trong `build_preview` **chỉ** cho item chưa có hint `verified`/`launchpad`; chạy song song (ThreadPoolExecutor ≤ 8), ngân sách tổng 15 s; hết ngân sách / lỗi mạng → item dùng nguồn 3 + warning host "Launchpad not reachable: N package(s) rely on install time only".
- Setting mới `snapshot_lookup`: `launchpad` (mặc định) | `off`. UI Settings thêm select trong nhóm *Checkpoints & rollback*, hint ghi rõ cần ra `api.launchpad.net` (qua proxy nếu có).
- Cache: bảng `snapshot_hints` chính là cache; không tra lại khi đã có hàng `launchpad`/`verified`.

## 5. Preview & thông điệp

- Mỗi item preview thêm `snapshot_source` (`verified`|`launchpad`|`install-time`); UI modal rollback: cột Snapshot kèm badge nhỏ nguồn (verified xanh, launchpad xanh dương, install-time xám) + tooltip.
- Warning host (thay warning "install time unknown" cũ vẫn giữ): `"{n} package(s) rely on the install time only (not verified): a version installed by an earlier rollback or by hand may not be in that snapshot"` khi n > 0.
- Helper `rollback-check` khi apt báo *Version not found*: thông điệp mới
  `"not found in snapshot <ts>: pkg=ver, ... - the version exists in the Ubuntu archive at another date; AnsiPatch could not determine when (enable Settings > Snapshot lookup, or add them to Rollback exclusions / downgrade by hand)"` — helper biết `<ts>` vì targets có `snapshot`; gom theo snapshot.

## 6. Ngoài phạm vi

Dò lùi nhiều snapshot trên host (tốn 5–20 MB index mỗi lần) — không làm; nếu cả 3 nguồn sai, job fail sạch như hiện nay.

## 7. Kiểm thử bắt buộc

- `test_rollback.py`: ưu tiên nguồn (verified > launchpad > install-time), clamp, upsert rules, backfill từ checkpoint + plan rollback, item `snapshot_source`, warning.
- `test_launchpad.py`: parser với fixture JSON (2 entries Updates/Security như số đo trên), quy tắc chọn mốc (superseded ≥ 2h, < 2h, chưa superseded, chỉ Release), lỗi mạng/timeout → None, setting `off` → không gọi.
- `test_db.py`: migration v4 → v5 (tạo bảng, user_version = 5, idempotent).
- Lab (Fable làm sau deploy): rollback lại job #26 phải **thành công** (openssl/sudo/libssl3t64 lấy từ `20260926T125410Z` nguồn verified).
