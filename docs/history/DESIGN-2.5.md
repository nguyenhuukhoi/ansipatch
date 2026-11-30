> **Lịch sử:** thiết kế 2.5.0, đã làm ở 2.5.0 (sai khác: [WORKLOG.md](WORKLOG.md) §35) — hành vi hiện tại: [ARCHITECTURE.md](../ARCHITECTURE.md), [DEPLOY.md](../DEPLOY.md), [SECURITY.md](../SECURITY.md).

# AnsiPatch 2.5.0 — thiết kế (Fable, 2026-11-25)

**Phạm vi:** đóng nốt các mục còn mở sau 2.4.0 (`TEST-20261125-v2.4.0.md` §3, BACKLOG #14/#15). Người dùng đã quyết **chỉ giữ AnsiPatch** trên `.97`: stack cũ (Aegis Patch Control + worker, Semaphore, patch-dashboard, tunnel Wazuh, các facade nginx 8443–8450) đã gỡ ngày 25/11 (backup `~/legacy-patch-stack-backup-20261125.tgz` trên `.97`, có chứa token/khóa → không chép vào repo). nginx giữ lại để làm TLS cho AnsiPatch (mục D).

Nguyên tắc chung không đổi: code tiếng Anh, không CDN, CSP `'self'`, mọi API ghi cần `X-Requested-With: ansipatch`, schema qua `PRAGMA user_version`, mỗi thay đổi có unit test, docs không ghi cứng số bản.

## A. Job bị giết khi service dừng → `interrupted` + cleanup khi khởi động lại

**Vấn đề đã đo:** job #48 (scan lab-alma9) chạy đúng lúc deploy 2.3.1 restart service. systemd kill cả control-group → `ansible-playbook` chết, thread runner kết thúc `status=failed, rc=None`, `_finalize` ghi host `not processed: the play stopped early…` (sai nguyên nhân) và không chạy `cleanup.yml` (chỉ chạy khi canceled/timeout) → `/var/tmp/ansipatch-48` còn trên host, phải xóa tay. `recover_jobs()` lúc khởi động chỉ xử lý job còn `running` trong DB, không xử lý job đã kịp finalize sai.

**Thiết kế:**

1. **Schema v6:** `jobs.cleanup_pending INTEGER NOT NULL DEFAULT 0`. Migration: `ALTER TABLE … ADD COLUMN`, `PRAGMA user_version = 6`; backfill = 0 (job cũ không dọn lại).
2. **Máy trạng thái:**
   - `mark_job_running()` đặt `cleanup_pending = 1` (helper dir sắp được tạo trên host).
   - `_finalize()` đặt `cleanup_pending = 0` khi playbook **tự kết thúc** (`runner_status in ('successful','failed')` **và** `rc is not None`): block `always` của playbook đã xóa helper dir.
   - `canceled` / `timeout` / `rc is None` / `error` → giữ 1; `_cleanup()` chạy xong (dù có host lỗi) → đặt 0 (host lỗi đã được ghi vào event như hiện nay).
3. **Dừng service:** `JobRunner.stop()` đặt `self._stopping = True` trước khi cancel. `_finalize()` khi `self._stopping` và `rc is None`: job `failed`, `summary.error = "interrupted: AnsiPatch was stopped while the job ran"`, host còn `pending/running` → `failed`, `error = "interrupted by server restart"` (thay cho "not processed…"). Không chạy cleanup lúc dừng (systemd `TimeoutStopSec` không đủ) — để mục 4.
4. **Khởi động:** `recover_jobs()` như cũ (job còn `running` trong DB → interrupted) **và** trả thêm danh sách job có `cleanup_pending = 1` đã kết thúc. `JobRunner.start()` gọi `_start_cleanup()` cho từng job đó (host từ `job_inventory_hosts`, host đã xóa bỏ qua), ghi event `ansipatch_cleanup` "cleanup after restart: …". Chạy nền, không giữ slot, giới hạn `MAX_FORKS`.
5. **Checklist deploy:** module `app/idle.py` chạy bằng `python -m app.idle` (đọc thẳng SQLite, không cần đăng nhập): in các job `queued/running`, exit 1 nếu có, exit 0 nếu rảnh. README mục *Upgrading*: `python -m app.idle && sudo systemctl restart ansipatch`. WORKLOG/DEPLOY ghi quy trình.
6. **Test:** máy trạng thái `cleanup_pending` (4 nhánh), `recover_jobs` trả job cần dọn, `_finalize` khi `_stopping`, `app.idle` exit code, migration v5→v6 giữ dữ liệu.

## B. Rate-limit đăng nhập: không khóa theo user, chỉ làm chậm

**Vấn đề:** 2.4.0 khóa cả key `user:<name>` → ai cũng khóa được `admin` 60 s–15 phút từ IP bất kỳ (TEST-v2.4.0 §3).

**Thiết kế:** giữ nguyên khóa theo **IP** (5 lần sai → 60 s, nhân đôi tới 900 s, 429 + `Retry-After`). Key **user** không khóa nữa mà làm chậm: sau `MAX_FAILURES` lần sai liên tiếp của một tên user (mọi IP), **mỗi** lần đăng nhập tên đó (đúng hay sai) chờ `min(USER_DELAY_BASE_S × 2^(k−5), USER_DELAY_MAX_S)` giây với k = số lần sai liên tiếp (2 s, 4 s, 8 s, 10 s…), bằng `asyncio.sleep` trước khi kiểm mật khẩu. Đăng nhập đúng xóa key user như cũ. Tối đa `MAX_DELAYED_LOGINS = 20` phiên đang chờ cùng lúc (semaphore); vượt → 429 `Retry-After: 5` để kẻ dò không làm cạn kết nối. `FAILED_LOGIN_DELAY_S` hiện có giữ nguyên. Log: `slowed login for 'admin' from <ip>: waited N s`. SECURITY.md §2.5 viết lại; test cũ "user key locked" đổi thành "user key delayed, never locked"; test IP vẫn khóa.

## C. BACKLOG #15 — dò lùi snapshot trên host khi cả 3 nguồn sai

**Bối cảnh:** `rollback-check` chạy `apt-get -s install name=version` trong universe snapshot-only; thiếu gói → fail sạch với thông điệp "not found in snapshot <ts>…". Nguồn mốc: verified > Launchpad > install-time ([ROLLBACK-SNAPSHOT-HINTS-DESIGN.md](ROLLBACK-SNAPSHOT-HINTS-DESIGN.md)). Khi Launchpad tắt/không trả lời và install-time sai (gói cài từ mirror cũ, hoặc cài lại bởi rollback trước), phiên bản nằm ở snapshot **sớm hơn**.

**Thiết kế (helper, chỉ chạm gói thiếu):**

1. Setting mới `snapshot_probe_max` (int, mặc định 3, 0 = tắt, tối đa 6) → extravar `snapshot_probe_max` → `rollback-check --probe-max N --apt-root <ansipatch_rb_apt_root> --snapshot-url <url>`.
2. Trong `cmd_rollback_check`, khi mô phỏng báo thiếu và `probe_max > 0`: với mỗi gói thiếu lấy mốc `ts` của nó; ứng viên = `ts − 1d, −3d, −7d, −14d, −30d, −60d` (lấy `probe_max` mốc đầu, gộp trùng giữa các gói). Vòng lặp: ghi stanza `-updates` của mốc ứng viên vào `<apt-root>/sources.list.d/probe-<ts>.sources` (release pocket đã có ở stanza mới nhất), `apt-get update` với cùng `ANSIPATCH_APT_OPTS` (index các snapshot đã tải là bất biến → apt không tải lại, mỗi lần dò chỉ tốn Packages của `-updates` ở mốc mới, ~1–3 MB), chạy lại mô phỏng; dừng khi không còn thiếu hoặc hết ứng viên.
3. Gói tìm thấy: cập nhật `action["snapshot"] = <ts tìm thấy>` trong state, warning `"snapshot probing: openssl=3.0.13-0ubuntu3.4 found at <ts> (hint <ts cũ> was wrong)"`. Vẫn thiếu sau khi dò: HelperError như hiện nay, thêm "after probing N earlier snapshot(s)".
4. Report (`cmd_report` kind rollback) in thêm `snapshots_used: {name: ts}` lấy từ state actions. Server: `JobContext._verified_hints` ưu tiên `result["snapshots_used"][name]` hơn snapshot trong plan khi ghi hint `verified` → lần rollback sau dùng thẳng mốc đúng, không dò lại. Preview rollback (`snapshot_source`) không đổi.
5. Dry run cũng dò (mô phỏng + tải .deb về universe riêng, không cài) → kiểm được trên lab mà không đổi gói.
6. Ngoài phạm vi: dò lùi tiến (mốc muộn hơn), gói không phải Ubuntu amd64/i386 (helper vẫn từ chối như cũ).
7. Test unit (helper, mock `run`): thiếu → dò 1 mốc thấy → state cập nhật + warning; dò hết vẫn thiếu → lỗi nêu số mốc; `probe_max = 0` → hành vi cũ; `_verified_hints` dùng `snapshots_used`. Test lab (Fable): tắt `snapshot_lookup`, xóa hint `verified` của 1 gói trong checkpoint #26 (chỉ trên DB lab), rollback **dry run** #26 → event "snapshot probing: … found at …", hint verified ghi lại.

## D. TLS bằng nginx trên `.97` + `--forwarded-allow-ips`

1. Cert tự ký mới `/etc/ansipatch/tls/ansipatch.{crt,key}` (CN/SAN `192.0.2.97`, `lab-ansible`, 825 ngày), key 0600 root, nginx đọc được qua group.
2. Site `/etc/nginx/sites-available/ansipatch.conf` (symlink vào `sites-enabled`): `80` → 301 sang https; `443 ssl` TLS 1.2/1.3, `proxy_pass http://127.0.0.1:8080`, `X-Forwarded-Proto https`, `X-Forwarded-For`, `Host`; `location /ws` (router WebSocket) thêm `proxy_http_version 1.1`, `Upgrade`/`Connection "upgrade"`, `proxy_read_timeout 3600`; `client_max_body_size 2m`; HSTS `max-age=86400` (lab). Không thêm header bảo mật khác ở nginx — app đã phát (tránh trùng).
3. Unit `ansipatch.service`: `--host 127.0.0.1 --forwarded-allow-ips 127.0.0.1` (uvicorn tin `X-Forwarded-*` chỉ từ nginx) → cookie `Secure`, rate-limit theo IP thật. Port 8080 không còn mở ra ngoài; mọi script/test chuyển sang `https://192.0.2.97/` với `-k`.
4. README *Run as a service* + *Security*: thêm mục "Behind nginx (TLS)" với file mẫu; nhắc lại `forwarded-allow-ips` bắt buộc khi đổi host bind.
5. Kiểm sau deploy (Fable): `curl -k -I https://…/` có HSTS + CSP; cookie có `Secure`; `/ws` live console chạy qua nginx; `http://…:8080` từ ngoài → connection refused; rate-limit khóa theo IP máy trạm (journal ghi IP thật, không phải 127.0.0.1).

## E. Docs / backlog

- BACKLOG: #14 đóng (Aegis gỡ 25/11), #15 đóng (mục C); xóa ghi chú "Package search đang chờ duyệt" (đã có từ 2.2). Ghi thêm mục mới nếu phát sinh.
- CHANGELOG 2.5.0; SECURITY.md (§2.5 user delay, mục nginx/forwarded); README (Upgrading, nginx); WORKLOG mục v2.5; DEPLOY log.
- Version: `app/__init__.py` = `2.5.0`, tag `v2.5.0` sau khi kiểm chứng lab.

## F. Thứ tự làm (Opus) và kiểm (Fable)

1. Nhánh `v2.5` từ `main`: A → B → C → D (file cấu hình mẫu trong `deploy/nginx/ansipatch.conf` + `deploy/ansipatch.service` để README trỏ tới) → E; pytest xanh (cả test cũ).
2. Deploy `.97`: `python -m app.idle` phải rảnh → backup `data/ansipatch.db.v7.bak` + `~/ansipatch-2.4.0-src.tgz` → rsync → `pip install -r requirements.txt` (nếu đổi) → cert + nginx site → sửa unit → `daemon-reload` → restart → `/api/system` qua https = 2.5.0, `PRAGMA user_version = 6`.
3. Fable kiểm độc lập (UI qua https, A bằng cách restart service khi có scan dry trên lab-alma9 → job `interrupted` + cleanup sau khởi động; B bằng 6 lần sai từ máy trạm; C dry-run #26 như §C.7; D như §D.5) rồi mới gắn tag, cập nhật system-info/memory.
