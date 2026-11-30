> **Lịch sử:** nhật ký deploy lên lab từ 1.0 tới 2.6 (tên cũ `DEPLOY-20261116.md`) — cách cài/nâng cấp hiện tại: [DEPLOY.md](../DEPLOY.md); dữ kiện lab nằm ngoài repo.

# AnsiPatch — Deploy log 16/11/2026

## Vị trí
- Node: `192.0.2.97` (lab-ansible), code tại `/home/ubuntu/ansipatch`, venv riêng `.venv`.
- Service: systemd `ansipatch` (enable, auto-restart), port **8080**.
- UI: `http://192.0.2.97:8080/` — user `admin` (mật khẩu đã gỡ khỏi file này, xem tài liệu lab ngoài repo).
- SSH key tool dùng: `/home/ubuntu/.ssh/ansipatch_key` (copy từ key lab, giữ ngoài repo), user mặc định `ubuntu`.

## Các bước đã làm
1. `tar` source từ workstation → `.97`, `run.sh setup` (pip qua proxy FPT, cài ansible-core 2.21.6 + ansible-runner 2.4.3 trong venv riêng).
2. Chạy thử bằng nohup, lấy password admin đầu tiên từ console → đổi password, set settings (`ssh_key_path`, `default_ssh_user=ubuntu`).
3. Add 7 host `.91–.97` (group `lab`) qua API.
4. Chuyển sang systemd service `ansipatch`.

## Kết quả test thật (lần đầu playbook chạm Ansible thật)
| Job | Kết quả |
|---|---|
| #1 scan lab-prometheus | **failed** — known_hosts trên `.97` còn key cũ của `.92` (lab tái dùng IP). Lỗi báo đúng per-host. Fix: `ssh-keygen -R` cho dải `.91–.97` |
| #2 scan lab-prometheus | success — Ubuntu 24.04.5, 98 updates / 81 security, không cần reboot |
| #3 scan all (7 host) | success 7/7, ~37s/host serial theo queue |
| #4 patch dry-run security lab-prometheus | success — liệt kê đúng 81 gói sẽ nâng |

**Chưa chạy patch thật** — Claude Code chặn hành động thay đổi hệ thống; user tự chạy trên UI (chọn host → Patch → mode security → bỏ dry-run).

## Lưu ý quan trọng
- (Đã giải quyết 25/11: stack cũ đã gỡ, chỉ giữ AnsiPatch — BACKLOG #14.) Trên `.97` **đã có sẵn một tool patch management khác: Aegis Patch Control** (`/opt/aegis-patch`, systemd `aegis-patch`, port 80, chạy từ 15/11, FastAPI + React + Semaphore, docs đầy đủ trong repo đó) — không có trong system-info trước đây. Hai tool chạy song song không đụng port. Cần quyết định giữ cái nào về lâu dài.
- Bẫy đã gặp lại khi deploy: `pkill -f` match chính command line của session SSH → tự kill session. Dùng pattern dạng `[u]vicorn`.
- CSRF: mọi request ghi (POST/PUT/DELETE) vào API phải kèm header `X-Requested-With: ansipatch`.
- Known_hosts stale khi lab đổi/tái dùng IP: xóa bằng `ssh-keygen -R <ip>` trên `.97` rồi scan lại (tool dùng `accept-new`).

## Update v2 (cùng ngày, 22:14)

- Deploy **v2.0.0 Checkpoint & Rollback + reboot job** lên `.97` (backup DB trước: `data/ansipatch.db.v1.bak`). Migration DB v1→v2 chạy sạch, service active, UI HTTP 200.
- Verify trên lab: dry-run patch job #7 chụp checkpoint OK (manifest 19.7KB, archive /etc tự xóa vì dry-run); `rollback-preview` từ chối đúng job dry-run và job v1 không có checkpoint (kèm message rõ).
- User đã tự chạy **patch thật đầu tiên** qua UI (job #6, lab-netbox, security, 72 gói changed) → host còn 0 security update, đang reboot-required.
- Lưu ý từ quá trình code v2 (đo thật): snapshot.ubuntu.com mỗi pocket chỉ giữ 1 version/gói → rollback lấy version cũ theo **snapshot tại thời điểm gói được cài** (đọc mtime `/var/lib/dpkg/info/*.list`), add source deb822 tạm thay vì `--snapshot`. Chi tiết WORKLOG §9.
- Còn 3 điểm chưa verify được (cần lần rollback thật đầu tiên): `apt-cache madison` với source snapshot, `apt-get -s` báo đủ các version thiếu không, `needrestart -r a -l` không hỏi prompt. **Không reboot `.97` bằng tool** — nó là server AnsiPatch.


## Update v2.1 — 17/11/2026 06:49 (ghi lại 25/11 từ dấu vết trên `.97`)

Không có ghi chép lúc làm; dựng lại từ mtime file và journal (giờ `+07`):

| Dấu vết | Giá trị |
|---|---|
| Backup DB trước deploy | `data/ansipatch.db.v2.bak` — mtime **17/11 06:49:51**, 237 568 B (DB schema v2 của bản 2.0) |
| Restart service | journal: `Stopping/Started ansipatch.service` **06:49:52** |
| Code mới | `app/jobnames.py` 06:32, `app/routes/groups.py` 06:42 (tên job + host groups, WORKLOG §12) |
| Migration | v2 → v3: cột `jobs.name` + backfill tên, bảng `host_groups` backfill từ nhãn host |

## Update v2.2 — 17/11/2026 07:39 (ghi lại 25/11)

| Dấu vết | Giá trị |
|---|---|
| Backup DB | `data/ansipatch.db.v3.bak` — mtime **17/11 07:39:53**, 356 352 B (schema v3) |
| Restart | **07:39:54** (journal); `app/__init__.py` = `2.2.0` (mtime 07:24) |
| Restart lần 2 | **07:50:27**, ngay sau khi `app/routes/packages.py` được sửa (mtime 07:50:26) |
| Chỉ static | `static/app.js` mtime 08:15 (phân trang + toolbar dính, WORKLOG §18) — không cần restart |
| Migration | v3 → v4: `installed_packages`, `hosts.last_pkg_sync_at`, `pending_updates.base_name` |
| Ghi nhận sau (review 25/11) | test trên bản deploy: 246 passed, 1 failed (`test_search_exact_first_glob_scope_pagination` chưa theo hành vi `q` rỗng → 200) |

## Update v2.3.0 — 25/11/2026 06:27

Bản sửa theo [REVIEW-20261125.md](REVIEW-20261125.md) (chi tiết WORKLOG §19–23). Trước khi làm: 0 job queued/running (job cuối #41 = daily scan 06:00, success).

| Bước | Lệnh / kết quả |
|---|---|
| Test trước deploy | bản copy tạm `~/ansipatch-next` + venv của service: **282 passed**; `tests/test_playbooks.py` 10 passed |
| Dừng service | `sudo systemctl stop ansipatch` 06:27:42 — làm **trước** backup vì DB ở WAL mode (`ansipatch.db-wal` 4.3 MB lúc đó): stop để SQLite checkpoint WAL vào file chính, sau stop không còn file `-wal` |
| Backup DB | `cp data/ansipatch.db data/ansipatch.db.v4.bak` (1 822 720 B, schema v4) |
| Backup source | `tar czf ~/ansipatch-2.2.0-src.tgz -C ~ --exclude=ansipatch/data --exclude=ansipatch/.venv ansipatch` (543 605 B) |
| Deploy | giải nén tar của workspace đè lên `~/ansipatch` (loại `data/`, `__pycache__`, `docs/screenshots`) → `sudo systemctl start ansipatch` 06:27:42; `systemctl is-active` = `active`, journal không lỗi migration |
| Trang | `curl /` → `style.css?v=2.3.0`, `app.js?v=2.3.0`; `/static/app.js` → `cache-control: no-cache` + `etag` |
| API | login OK; `GET /api/system` → `version 2.3.0`, Python 3.12.3, ansible-core 2.21.6, runner 2.4.3; `GET /api/settings` có `"snapshot_lookup": "launchpad"` |
| DB | `PRAGMA user_version` = **5**; `job_hosts` có FK `ON DELETE SET NULL`, 131 dòng, 11 dòng host đã xoá → `host_id NULL`, `foreign_key_check` rỗng; `snapshot_hints` 613 install-time + 70 verified |
| Hint | `openssl`/`libssl3t64` `3.0.13-0ubuntu3.15` → `20260926T125410Z` **verified** (rollback #14); `tmux 3.4-1ubuntu0.1` → `20260926T125447Z` verified (#40) |
| Preview #26 | `GET /api/jobs/26/rollback-preview`: libssl3t64, openssl, sudo → `20260926T125410Z` / `verified` (trước: `20261117T010138Z` → #27/#28 fail) |
| Dọn | xoá `~/ansipatch-next`, `/tmp/ap-next.tgz` và file kiểm tra tạm trên `.97` |

**Không** chạy job patch/rollback/reboot nào (để reviewer thử rollback lại #26).

**Lưu ý vận hành:** service `ansipatch` **không có proxy** trong môi trường (systemd không đọc `/etc/environment`; đo: gọi thẳng `api.launchpad.net` treo tới timeout, qua `proxy.example.net:80` trả lời trong ~1 s). Muốn bật tra Launchpad cho rollback: `sudo systemctl edit ansipatch` → `[Service]` / `Environment=HTTPS_PROXY=http://proxy.example.net:80` → `sudo systemctl restart ansipatch`. Chưa làm (không có trong yêu cầu). Rollback về 2.2.0 nếu cần: stop, `cp data/ansipatch.db.v4.bak data/ansipatch.db` (xoá `-wal`/`-shm` nếu có), giải nén `~/ansipatch-2.2.0-src.tgz` vào `~`, start.

## Update v2.3.1 — 25/11/2026 07:10 (+ 07:12)

Chi tiết WORKLOG §24–28. Repo git cục bộ: tag `v2.3.1`.

| Bước | Lệnh / kết quả |
|---|---|
| Proxy cho service (06:56) | tạo `/etc/systemd/system/ansipatch.service.d/override.conf` (`HTTPS_PROXY`, `HTTP_PROXY` = `http://proxy.example.net:80`, `NO_PROXY` như `/etc/environment`) → `daemon-reload` + `restart` 06:56:54 (0 job queued/running); `DropInPaths=…/override.conf`; `/proc/<MainPID>/environ` có đủ 3 biến |
| Kiểm Launchpad | xoá tạm 2 hint `verified` của job #38 → preview 1.4 s: `tmux` `20261021T033808Z`, `needrestart` `20261117T220953Z`, cả hai `launchpad`; khôi phục 2 dòng `verified` cũ |
| Test trước deploy | `~/ansipatch-next` + venv service: 285 passed (lần 1), 286 passed (sau mục `scope=security`) |
| Deploy lần 1 (07:10:34) | 0 job active; `systemctl stop` → không còn `-wal`; `cp data/ansipatch.db data/ansipatch.db.v5.bak` (1 986 560 B, schema v5); `tar czf ~/ansipatch-2.3.0-src.tgz -C ~ --exclude=ansipatch/data --exclude=ansipatch/.venv --exclude=__pycache__ --exclude=.pytest_cache ansipatch` (231 111 B); giải nén tar workspace (loại `.git`, `data/`, cache, `docs/screenshots`) → `start`; `active` |
| Deploy lần 2 (07:12:52) | thêm `scope=security` (yêu cầu tới sau lần 1); không backup lại (schema không đổi). **Sự cố:** lúc stop có scan #48 (lab-alma9, client `192.0.2.240`) đang chạy → `failed` "not processed" (script in `active jobs: 1` nhưng không dừng — từ nay kiểm phải chặn) |
| Sau deploy | `active`; `GET /api/system` → `2.3.1`, ansible-core 2.21.6, runner 2.4.3; `/` → `<meta name="ansipatch-version" content="2.3.1">`, `style.css?v=2.3.1`, `app.js?v=2.3.1`; `/static/app.js` `cache-control: no-cache` + ETag, không còn `const VERSION = "` |
| pytest cây đang chạy | `~/ansipatch/.venv/bin/python -m pytest -p no:cacheprovider` → **286 passed** |
| Journal | từ 07:10:30: không có `error`/`exception`/`traceback` |
| Kiểm chỉ đọc | preview #38 (Launchpad lần 2, rồi khôi phục `verified`); `scope=security` 77 gói / `pending` 117; scan #52 lab-ansible `success`; UI headless 0 lỗi JS; dry-run patch #49 của client khác → `/etc archive skipped (dry run)` |
| Dọn | xoá `~/ansipatch-next`, `/tmp/ap-next.tgz`, `/tmp/ap.tgz`, cookie + script/backup hint tạm trong `/tmp` |

**Không** chạy job patch/rollback/reboot nào (các job #49–#55 trên lab-alma9 là của client khác). Rollback về 2.3.0: stop, `cp data/ansipatch.db.v5.bak data/ansipatch.db` (xoá `-wal`/`-shm` nếu có), giải nén `~/ansipatch-2.3.0-src.tgz` vào `~`, start (drop-in proxy giữ được với 2.3.0).

## Update v2.4.0 — 25/11/2026 08:14

UI mới + gia cố bảo mật lớp web (chi tiết CHANGELOG `[2.4.0]`, [SECURITY.md](../SECURITY.md), [UI-DESIGN-2.4.md](../UI-GUIDE.md)). Repo git cục bộ: nhánh `ui-2.4` (`8c00756`) merge vào `main` (merge commit `0f2ee7b`, không rebase, không xung đột), tag `v2.4.0`. Schema giữ **v5**.

| Bước | Lệnh / kết quả |
|---|---|
| Test trước deploy | giải nén tar workspace vào `~/ansipatch-next` + venv service: **303 passed** |
| Kiểm job (chặn) | `GET /api/jobs?status=running` = `[]`, `?status=queued` = `[]` — kiểm lần 2 ngay trước `stop` trong cùng script, có `exit` nếu khác `[]` |
| Dừng service | `sudo systemctl stop ansipatch` 08:14:08 → `inactive`; không còn `-wal` |
| Backup DB | `cp data/ansipatch.db data/ansipatch.db.v6.bak` (2 285 568 B; tên `v6` theo thứ tự lần backup, schema thật vẫn **v5**) |
| Backup source | `tar czf ~/ansipatch-2.3.1-src.tgz -C ~ --exclude=ansipatch/data --exclude=ansipatch/.venv --exclude=__pycache__ --exclude=.pytest_cache ansipatch` (250 333 B) |
| Deploy | tar workspace `main` sau merge (loại `.git`, `data`, `.venv`, `__pycache__`, `.pytest_cache`; 75 file = `git ls-files`) giải nén đè `~/ansipatch`, xoá `__pycache__`/`.pytest_cache` cũ → `sudo systemctl start ansipatch` 08:14:09; `active`, drop-in proxy `override.conf` vẫn còn (`DropInPaths`) |
| Journal | từ 08:14:08: 0 dòng `error`/`exception`/`traceback`; startup complete |
| Header `GET /` | `content-security-policy: default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; font-src 'self'; connect-src 'self'; object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'none'`, `x-content-type-options: nosniff`, `x-frame-options: DENY`, `referrer-policy: same-origin`, `permissions-policy: camera=(), microphone=(), geolocation=()`, `cache-control: no-cache` (`curl -I /` trả `405` vì route `/` chỉ GET từ trước 2.4 — header vẫn có) |
| Static / API | `/static/app.js` → `cache-control: no-cache` + ETag; `/api/*` → `cache-control: no-store` |
| OpenAPI | `GET /openapi.json` không cookie → **401**; có cookie → 200; `/docs` → 404 |
| Phiên bản | `GET /api/system` → `2.4.0`, Python 3.12.3, ansible-core 2.21.6, runner 2.4.3; `/` → `<meta name="ansipatch-version" content="2.4.0">`, `style.css?v=2.4.0`, `app.js?v=2.4.0`; từ máy trạm `http://192.0.2.97:8080/` → 200 |
| DB | `PRAGMA user_version` = **5** |
| pytest cây đang chạy | `~/ansipatch/.venv/bin/python -m pytest -p no:cacheprovider` → **303 passed** |
| md5 | 31 file `app/`, `ansible/`, `static/` trên `.97` trùng workspace từng file (md5 của danh sách: `674c5a1f…`) |
| Kiểm chỉ đọc | login OK; `GET /api/dashboard` 200: 8 host, 7 có bản vá bảo mật (427), 636 pending, `jobs_running` 0, `jobs_queued` 0 |
| Dọn | xoá `~/ansipatch-next`, `/tmp/ap-2.4.0.tgz`, cookie tạm |

**Không** chạy job patch/rollback/reboot nào. Rollback về 2.3.1: kiểm 0 job active, stop, `cp data/ansipatch.db.v6.bak data/ansipatch.db` (xoá `-wal`/`-shm` nếu có), giải nén `~/ansipatch-2.3.1-src.tgz` vào `~`, start (drop-in proxy giữ nguyên).

## Update v2.5.0 — 25/11/2026 10:39 (+ nginx TLS)

Job bị ngắt + dọn khi khởi động, rate-limit không khóa user, dò lùi snapshot, nginx TLS (chi tiết CHANGELOG `[2.5.0]`, WORKLOG §34–37, [DESIGN-2.5.md](DESIGN-2.5.md)). Repo git cục bộ: nhánh `v2.5` (`c4b25ef`) merge vào `main` (merge commit `34a4e4c`); tag `v2.5.0` **chưa** gắn (Fable gắn sau kiểm độc lập). Schema **v5 → v6**. Từ bản này UI lab là **`https://192.0.2.97/`** (cert tự ký), port 8080 chỉ còn `127.0.0.1`.

| Bước | Lệnh / kết quả |
|---|---|
| Test trước deploy | `git archive` HEAD nhánh `v2.5` giải nén vào `~/ansipatch-2.5-test` + venv service (`PYTHONPATH=.`): **336 passed** |
| Kiểm A thật (trước deploy) | bản sao DB trong `/tmp/ap25-data` (schedule tắt, id job ≥ 9001) + unit tạm `systemd-run --unit=ap25-scratch-N -p KillMode=control-group` trên `127.0.0.1:8082`; `systemctl stop` khi scan #9001 lab-alma9 đang chạy (cgroup: uvicorn, 2 ansible-playbook, ssh) → `failed` / `interrupted: AnsiPatch was stopped while the job ran` / `cleanup_pending=1`; khởi động lại → `cleanup after restart: helper directories removed on 1 host(s)`. Dữ liệu tạm đã xoá (WORKLOG §36) |
| Kiểm rảnh (chặn) | `PYTHONPATH=~/ansipatch-2.5-test .venv/bin/python -m app.idle --data-dir ~/ansipatch/data` → `idle` (exit 0) — lần 1 trước backup, lần 2 ngay trước `start`; script `set -e` thoát nếu bận |
| Backup source | `tar czf ~/ansipatch-2.4.0-src.tgz -C ~ --exclude=ansipatch/data --exclude=ansipatch/.venv --exclude=__pycache__ --exclude=.pytest_cache ansipatch` (927 364 B) — **trước** khi đụng nginx/unit |
| Cert | `/etc/ansipatch/tls/ansipatch.crt` (0644) + `ansipatch.key` (**0600 root:root**; nginx master chạy root đọc), RSA 3072, SHA-256, CN `192.0.2.97`, SAN `IP:192.0.2.97, DNS:lab-ansible`, `serverAuth`, 825 ngày (hết hạn 27/02/2029) |
| nginx | `deploy/nginx/ansipatch.conf` → `/etc/nginx/sites-available/ansipatch.conf` (0644 root) + symlink `sites-enabled/ansipatch.conf`; `nginx -t` OK → `systemctl reload nginx` (10:38). nginx lắng nghe `0.0.0.0`/`[::]` `:80` và `:443` |
| Dừng service | `sudo systemctl stop ansipatch` 10:39:33 → `inactive`, không còn `-wal`/`-shm` |
| Backup DB | `cp data/ansipatch.db data/ansipatch.db.v7.bak` (2 293 760 B; schema thật **v5**) |
| Deploy | `git archive main` giải nén đè `~/ansipatch` chỉ các mục `app ansible static tests deploy docs README.md CHANGELOG.md requirements*.txt`; xoá `__pycache__`/`.pytest_cache` cũ. `requirements*.txt` **không đổi** từ 2.4.0 → không `pip install` |
| Unit | backup `~/ansipatch.service.2.4.0.bak`; `ExecStart=… uvicorn app.main:app --host 127.0.0.1 --port 8080 --workers 1 --forwarded-allow-ips 127.0.0.1` (trước: `--host 0.0.0.0`); drop-in proxy `override.conf` giữ nguyên (`DropInPaths`, `/proc/<pid>/environ` có 3 biến proxy) → `daemon-reload` → `start` 10:39:35; `active`; `ss`: uvicorn chỉ `127.0.0.1:8080` |
| Journal | từ 10:39:30: 0 dòng `error`/`exception`/`traceback`; `Uvicorn running on http://127.0.0.1:8080` |
| Phiên bản | `GET https://192.0.2.97/api/system` → `2.5.0`, Python 3.12.3, ansible-core 2.21.6, runner 2.4.3; `/` → `<meta name="ansipatch-version" content="2.5.0">`, `app.js?v=2.5.0`; `GET /api/settings` có `"snapshot_probe_max": 3` (mặc định, không lưu gì) |
| DB | `PRAGMA user_version` = **6**; cột `jobs.cleanup_pending` có; 0 job `cleanup_pending=1` |
| TLS / header | login qua https → cookie `HttpOnly; SameSite=lax; Secure`; `Strict-Transport-Security: max-age=86400` + CSP/`nosniff`/`DENY`/`same-origin`/`Permissions-Policy` (mỗi header một lần) |
| HTTP / 8080 | `http://192.0.2.97/` → `301 https://192.0.2.97/`; từ máy trạm `http://192.0.2.97:8080/` → curl rc=7 (**refused**); `/openapi.json` ẩn danh 401; `--path-as-is /static/../app/db.py` 404 |
| IP thật | journal `ansipatch.auth: login 'admin' from 192.0.2.240` (IP máy trạm, không phải `127.0.0.1`) |
| WebSocket | `curl --http1.1` Upgrade tới `wss://192.0.2.97/ws/jobs/60` (cookie + `Origin: https://192.0.2.97`) → `101 Switching Protocols` qua nginx, nhận event job live |
| Scan qua https | job **#60** "2.5.0 deploy check (scan via https)", lab-alma9: 10:40:04 → 10:40:25 **success** (`ok=1`, inventory 389 gói dnf, 6 pending, 0 security), `cleanup_pending=false` |
| pytest cây đang chạy | `~/ansipatch/.venv/bin/python -m pytest -p no:cacheprovider` → **336 passed** |
| md5 | 34 file `app/`, `ansible/`, `static/`, `deploy/` trên `.97` trùng workspace từng file (md5 danh sách: `286dae66…`) |
| Dọn | xoá `~/ansipatch-2.5-test`, `/tmp/ap-2.5.0.tgz`, script tạm, cookie (logout) |

**Không** chạy job patch/rollback/reboot nào; không đổi setting nào. Rollback về 2.4.0: `python -m app.idle` phải rảnh → stop → `cp data/ansipatch.db.v7.bak data/ansipatch.db` (xoá `-wal`/`-shm` nếu có) → giải nén `~/ansipatch-2.4.0-src.tgz` vào `~` → `sudo cp ~/ansipatch.service.2.4.0.bak /etc/systemd/system/ansipatch.service && sudo systemctl daemon-reload` → start. Muốn bỏ nginx: `sudo rm /etc/nginx/sites-enabled/ansipatch.conf && sudo systemctl reload nginx` (cert ở `/etc/ansipatch/tls/` không ảnh hưởng gì khi không dùng).

## Update v2.6.0 — 29/11/2026 16:26

Rollback dnf, rollback bằng filesystem snapshot, so sánh/khôi phục `/etc`, schedule reboot/một lần, lịch sử version gói, group không phân biệt hoa thường (chi tiết CHANGELOG `[2.6.0]`, WORKLOG §38–42, [DESIGN-2.6.md](DESIGN-2.6.md)). Repo git cục bộ: nhánh `v2.6`, code = commit `1c21dd4`; **chưa** merge vào `main`, **chưa** gắn tag `v2.6.0` (Fable làm sau khi test lab). Schema **v6 → v7**. Deploy do Fable chạy từng lệnh ssh theo các bước của `deploy26.sh` (dạng một script bị chặn bởi bộ phân loại quyền ở cả hai phiên Opus).

| Bước | Lệnh / kết quả |
|---|---|
| Test trước deploy | 25/11: `git archive` nhánh `v2.6` giải nén vào `~/ansipatch-2.6-test` + venv service: **406 passed** (trước commit `1c21dd4`, sửa rescue kernel); local Windows tại `1c21dd4`: 408 passed |
| Gói | `/tmp/ap-2.6.0.tgz` = `git archive 1c21dd4 app ansible static tests deploy docs README.md CHANGELOG.md requirements*.txt pytest.ini run.sh`, md5 `f2399d5c0297fddbf550516ed9c2af52` (trùng bản trên máy trạm) |
| Kiểm rảnh (chặn) | `.venv/bin/python -m app.idle` → `idle` (exit 0) trước backup và ngay trước `stop` |
| Backup source | `tar czf ~/ansipatch-2.5.0-src.tgz -C ~ --exclude=ansipatch/data --exclude=ansipatch/.venv --exclude=__pycache__ --exclude=.pytest_cache ansipatch` (963 612 B) |
| requirements | `requirements.txt` / `requirements-dev.txt` **không đổi** so với 2.5.0 → không `pip install` |
| Dừng service | `sudo systemctl stop ansipatch` 16:26:48; không còn `-wal`/`-shm` |
| Backup DB | `cp data/ansipatch.db data/ansipatch.db.v8.bak` (3 457 024 B; `user_version` **6**; group `lab, alma, distro-test, fs-test`) |
| Deploy | giải nén `/tmp/ap-2.6.0.tgz` đè `~/ansipatch` (không đụng `data/`, `.venv/`), xoá `__pycache__`/`.pytest_cache` cũ; unit systemd và nginx **không đổi** |
| Start | `sudo systemctl start ansipatch` 16:26:49 (gián đoạn ~1 s); `active` |
| Journal | 0 traceback; không có dòng `schema v7: merged N host group(s)` — đúng: 4 group không có tên trùng khi hạ chữ thường → không gộp |
| Phiên bản | `GET https://192.0.2.97/api/system` → `2.6.0`, Python 3.12.3, ansible-core 2.21.6, ansible-runner 2.4.3 |
| DB | `PRAGMA user_version` = **7**; `schedules` có `once_at`, `source_job_id`, `last_error`; `checkpoints` có `fs_snapshot_json`; 89 job / 14 host giữ nguyên; group không đổi |
| pytest cây đang chạy | `~/ansipatch/.venv/bin/python -m pytest` → rc 0, **408 passed**, 0 failed (log `/tmp/pytest26.log` trên `.97`) |
| Dọn | xoá `~/ansipatch-2.6-test`, `/tmp/ap-2.6.0.tgz`, `/tmp/ap26-req`, `/tmp/deploy26.sh`; `__pycache__` đã dọn |

Chưa chạy job patch/rollback/reboot/etc nào và chưa đổi setting nào (setting mới `fs_snapshot` = `auto`, `fs_snapshot_max_gb` = 4 là mặc định, chưa lưu gì): kiểm từng mục theo DESIGN-2.6 §F để Fable làm trên lab. Rollback về 2.5.0: `python -m app.idle` phải rảnh → stop → `cp data/ansipatch.db.v8.bak data/ansipatch.db` (xoá `-wal`/`-shm` nếu có) → giải nén `~/ansipatch-2.5.0-src.tgz` vào `~` → start (unit/nginx không đổi nên không cần `daemon-reload`).

### Hotfix 2.6.0 — 29/11/2026 17:02 (commit `ffc0353`)

Sửa rollback fs sau test lab (WORKLOG §43): chọn kernel boot tường minh (không còn thoát sớm khi kernel checkpoint đang chạy), xoá `/var/tmp/ansipatch-<patch job>` có trong snapshot.

| Bước | Lệnh / kết quả |
|---|---|
| Upload | `ansible/files/ansipatch_helper.py`, `ansible/rollback-fs.yml`, `app/runner.py`, `tests/test_fs_snapshot.py`, `CHANGELOG.md`, `docs/WORKLOG.md`, `docs/DEPLOY-20261116.md` (md5 trùng workspace) |
| Kiểm rảnh | chờ `python -m app.idle` = rảnh (một scan của phiên khác đang chạy) |
| Restart | `sudo systemctl restart ansipatch` 17:02:26; 0 traceback trong journal |
| pytest trên `.97` | `tests/test_fs_snapshot.py`: 32 passed |
| Lab lab-rocky-lvm (LVM thick, BLS) | patch #108 lại kernel `.22.1 → .28.1` (snapshot thick `ansipatch-108`); rollback fs đặt lịch bằng `POST /jobs/108/rollback` + `run_at` → schedule #5 chạy job #121: "Select the checkpoint kernel" = changed (grubby) → boot `5.14.0-741.22.1`; boot-reconcile xoá vmlinuz/initramfs/BLS của `.28.1` (warning `kernels removed from /boot: 5.14.0-741.28.1`); snapshot đã merge; không còn helper dir |
| Lab lab-ubuntu-lvm (thin, `/boot` riêng) | đang chạy 142, GRUB default 151: patch #118 (snapshot thay `ansipatch-113` → preview của job cũ báo "replaced by job #118"); rollback fs #122: grub-reboot changed → boot `6.8.0-142`, `distro-info` về bản checkpoint, `/var/tmp/ansipatch-118` bị task mới xoá |

## Update v2.7.0 — 29/11/2026 21:43

Đợt sửa review 29/11 (chi tiết CHANGELOG `[2.7.0]`), tag `v2.7.0` trên `main` (`d370626`). Schema giữ **v7**. Kèm chuyển bản cài từ user đăng nhập sang user riêng theo [DEPLOY.md](../DEPLOY.md) §10 + §13: `/home/ubuntu/ansipatch` (`User=ubuntu`) → **`/opt/ansipatch`** (`User=ansipatch`, unit mẫu có hardening). Mỗi lệnh một lần `ssh ubuntu@192.0.2.97 '<lệnh>'`, không script trên server. Bản cũ `/home/ubuntu/ansipatch` **giữ nguyên** làm đường lui.

| Bước | Lệnh / kết quả |
|---|---|
| Gói | trên máy trạm `git archive --format=tar.gz -o ansipatch-v2.7.0.tar.gz v2.7.0 app ansible static deploy tests run.sh requirements.txt requirements-dev.txt pytest.ini` (84 mục, md5 `f4c4fa97…`) → `scp` vào `/tmp/` của `.97` (md5 trùng) |
| Kiểm rảnh | `cd ~/ansipatch && .venv/bin/python -m app.idle` → `idle` (exit 0) lúc bắt đầu và ngay trước `stop`. `GET /api/jobs?limit=1` không phiên → 401, nên đọc DB chỉ-đọc: job cuối #139 lúc 10:20Z (17:20 giờ lab); schedule bật duy nhất `0 6 * * *` |
| Backup source | `tar czf ~/ansipatch-2.6.0-src.tgz -C ~ --exclude=ansipatch/data --exclude=ansipatch/.venv --exclude=__pycache__ --exclude=.pytest_cache ansipatch` (1 059 906 B) |
| User + thư mục | `sudo useradd --system --user-group --create-home --home-dir /home/ansipatch --shell /usr/sbin/nologin ansipatch` (uid 997); `sudo install -d -o ansipatch -g ansipatch -m 0755 /opt/ansipatch`; `sudo install -d -o ansipatch -g ansipatch -m 0700 /home/ansipatch/.ssh` |
| Code | `sudo -u ansipatch tar -xzf /tmp/ansipatch-v2.7.0.tar.gz -C /opt/ansipatch`; `sudo chmod 0755 /opt/ansipatch/run.sh` |
| venv | `cd /opt/ansipatch && sudo -u ansipatch env HTTPS_PROXY=<proxy lab> HTTP_PROXY=<proxy lab> ./run.sh setup` → rc 0: ansible-core 2.21.6, ansible-runner 2.4.3, fastapi 0.165.0, uvicorn 0.55.0 |
| Khoá + known_hosts | `sudo install -o ansipatch -g ansipatch -m 0600 /home/ubuntu/.ssh/ansipatch_key /home/ansipatch/.ssh/ansipatch_key`; `sudo install -o ansipatch -g ansipatch -m 0644 /home/ubuntu/.ssh/known_hosts /home/ansipatch/.ssh/known_hosts` |
| Kiểm khoá (trước khi dừng) | `sudo -u ansipatch ssh -o BatchMode=yes -o StrictHostKeyChecking=accept-new -i /home/ansipatch/.ssh/ansipatch_key ubuntu@<host> 'sudo -n true && echo OK'` → OK cho `192.0.2.134` (lab-alma10) và `192.0.2.97` (chính server) |
| Dừng | `sudo systemctl stop ansipatch` **21:43:25**; không còn `-wal`/`-shm` |
| Backup DB | `cd ~/ansipatch && .venv/bin/python -c "…sqlite3.connect('data/ansipatch.db').backup(sqlite3.connect('data/ansipatch.db.2.6.0.bak'))…"` → `integrity_check` ok, `user_version` 7, 139 job (5 861 376 B; còn `-shm` + `-wal` 0 byte do lần mở `mode=ro` để kiểm, vô hại) |
| Dữ liệu sang `/opt` | `sudo install -d -o ansipatch -g ansipatch -m 0700 /opt/ansipatch/data`; `sudo install -o ansipatch -g ansipatch -m 0600 /home/ubuntu/ansipatch/data/ansipatch.db.2.6.0.bak /opt/ansipatch/data/ansipatch.db` (bản chép bằng backup API); `sudo cp -a /home/ubuntu/ansipatch/data/checkpoints /opt/ansipatch/data/` (52 MB, `diff -r` trùng); `sudo chown -R ansipatch:ansipatch /opt/ansipatch/data` (0 file khác chủ). `data/jobs/` (thư mục làm việc của job đã xong) và các `ansipatch.db.v*.bak` **không** chép |
| Private key path | `cd /opt/ansipatch && sudo -u ansipatch .venv/bin/python -c "…UPDATE settings SET value=? WHERE key='ssh_key_path'…"` với `json.dumps('/home/ansipatch/.ssh/ansipatch_key')` → 1 dòng, `integrity_check` ok — **trước** lần start đầu |
| Unit | `cp /etc/systemd/system/ansipatch.service ~/ansipatch.service.2.6.0.bak`; `sudo cp /opt/ansipatch/deploy/ansipatch.service /etc/systemd/system/ansipatch.service`; `sudo systemctl daemon-reload`. Drop-in proxy `override.conf` giữ nguyên. nginx **không đổi** (`diff` với `deploy/nginx/ansipatch.conf` chỉ khác chú thích) |
| Rảnh (user mới) | `cd /opt/ansipatch && sudo -u ansipatch .venv/bin/python -m app.idle` → `idle: no queued or running job (/opt/ansipatch/data/ansipatch.db)` exit 0 |
| Start | `sudo systemctl start ansipatch` **21:44:34** → `active`; **gián đoạn ~70 s** |
| Journal | `Application startup complete`, `Uvicorn running on http://127.0.0.1:8080`; 0 dòng traceback/error. **Không** có dòng `restricted permissions`: `data/` và `ansipatch.db` đã được tạo sẵn 0700/0600 ở bước trên nên app không phải sửa gì. Cảnh báo `tzlocal` về `/etc/timezone` có từ 2.6.0 |
| Unit thật | `systemctl show ansipatch -p User -p UMask -p ProtectSystem` → `User=ansipatch`, `UMask=0077`, `ProtectSystem=full`; `DropInPaths=…/override.conf`; `/proc/<pid>/environ` có 3 biến proxy |
| Điểm hardening | `systemd-analyze security ansipatch` → **8.0 EXPOSED** (systemd 255; đúng như DEPLOY.md §5) |
| Smoke §9 | `systemctl is-active ansipatch nginx` → active/active; header CSP, `x-frame-options: DENY`, HSTS `max-age=86400`; `/` → `ansipatch-version" content="2.7.0`; `http://` → **301**; `/openapi.json` ẩn danh → **401**; từ máy trạm `:8080` → **rc=7**; `PRAGMA user_version` = **7**; `sudo stat` → `700 data`, `600 ansipatch.db` (+ `-wal`/`-shm` 600), chủ `ansipatch` |
| is_server | bằng code app, user `ansipatch`: `netinfo.local_addresses()` = `127.0.0.1, ::1, 192.0.2.97, fe80::…`; `server_flags` trên 14 host → chỉ **lab-ansible (#7)** true |
| become dưới hardening | `sudo systemd-run --wait --pipe --uid=ansipatch --gid=ansipatch -p NoNewPrivileges=yes -p PrivateTmp=yes -p ProtectSystem=full -p UMask=0077 -p RestrictSUIDSGID=yes /opt/ansipatch/.venv/bin/ansible all -i 192.0.2.134,192.0.2.97, -u ubuntu --private-key /home/ansipatch/.ssh/ansipatch_key -b -m command -a 'id -un'` → cả hai host `root` |
| Kiểm cần đăng nhập | **chưa làm**: đăng nhập admin, `GET /api/system` (`local_addresses`), *Settings → System*, scan lab-alma10 (#11) và lab-ansible (#7) qua API, `GET /api/hosts` — cần mật khẩu admin hiện có (không reset) |
| Dọn | xoá `/tmp/ansipatch-v2.7.0.tar.gz` |

Chưa chạy job nào trên 2.7.0, không đổi setting nào ngoài `ssh_key_path`.

**Rollback về 2.6.0** (dữ liệu phát sinh trên 2.7.0 sẽ mất; schema vẫn v7 nên DB của 2.7.0 cũng mở được bằng 2.6.0 nếu muốn giữ — chép bằng backup API rồi `chown ubuntu`):

```bash
cd /opt/ansipatch && sudo -u ansipatch .venv/bin/python -m app.idle     # phải in "idle"
sudo systemctl stop ansipatch
sudo cp /home/ubuntu/ansipatch.service.2.6.0.bak /etc/systemd/system/ansipatch.service   # User=ubuntu, /home/ubuntu/ansipatch
sudo systemctl daemon-reload                                            # drop-in proxy override.conf vẫn áp
# DB: /home/ubuntu/ansipatch/data/ansipatch.db là bản lúc dừng 21:43:25 (= ansipatch.db.2.6.0.bak), không cần chép lại
sudo systemctl start ansipatch
curl -sk https://127.0.0.1/ | grep -o 'ansipatch-version" content="[^"]*'   # 2.6.0
```

`ssh_key_path` trong DB cũ vẫn là `/home/ubuntu/.ssh/ansipatch_key`. Code 2.6.0 nguyên vẹn ở `/home/ubuntu/ansipatch` (bản sao: `~/ansipatch-2.6.0-src.tgz`); DB sạch: `~/ansipatch/data/ansipatch.db.2.6.0.bak`. Bản 2.7.0 ở `/opt/ansipatch` có thể để nguyên.

## Vận hành
```bash
# trên .97 (từ 2.7.0: /opt/ansipatch, user ansipatch)
cd /opt/ansipatch && sudo -u ansipatch .venv/bin/python -m app.idle   # trước MỌI restart: exit 1 = có job đang chạy/chờ
sudo systemctl status ansipatch nginx
sudo journalctl -u ansipatch -f
# reset password admin
cd /opt/ansipatch && sudo -u ansipatch ./run.sh reset-password
```

**Kiểm sau deploy có đăng nhập (Fable, 21:5x):** login 200; `GET /api/system` → 2.7.0, ansible-core 2.21.6, ansible-runner 2.4.3, `ansible-playbook` = `/opt/ansipatch/.venv/bin/ansible-playbook`, `local_addresses` có 192.0.2.97; `GET /api/hosts`: 14 host, `is_server` chỉ lab-ansible; job **#140** scan lab-alma10 → success (7 update chờ), `/var/lib/ansipatch/jobs` trên host rỗng sau job, `/var/tmp` không có `ansipatch-*`; job **#141** scan lab-ansible (chính server, user `ansipatch` + become) → success (118 update chờ); journal 10 phút: 0 traceback/error; `app.idle` (user `ansipatch`, `/opt/ansipatch`) → idle. Không đổi setting nào ngoài `ssh_key_path`.
