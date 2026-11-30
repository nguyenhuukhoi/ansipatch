# AnsiPatch — Tài liệu tham chiếu API

Tài liệu này mô tả **mọi** endpoint HTTP và WebSocket của AnsiPatch ở bản hiện tại, hình dạng
request/response, mã lỗi, hợp đồng marker `ANSIPATCH_RESULT` giữa helper trên host và server, cùng
extra vars / inventory / biến môi trường mà runner truyền cho Ansible.

Nguồn sự thật là code: `app/auth.py`, `app/routes/*.py`, `app/models.py`, `app/runner.py`,
`app/checkpoints.py`, `ansible/files/ansipatch_helper.py`. Khi code và tài liệu lệch nhau, code đúng —
hãy sửa tài liệu. Ký hiệu `file:hàm` chỉ chỗ trong code chứng minh cho câu viết.

Tài liệu liên quan: [DATABASE.md](DATABASE.md) (bảng, cột JSON, máy trạng thái),
[ARCHITECTURE.md](ARCHITECTURE.md), [SECURITY.md](SECURITY.md).

---

## 1. Quy ước chung

### 1.1 Địa chỉ, định dạng

- Gốc: `https://<host>/` (nginx TLS phía trước, uvicorn nghe `127.0.0.1:8080` — `deploy/`).
- Mọi API JSON nằm dưới `/api`; WebSocket ở `/ws/jobs/{id}`; UI là `/` và `/static/*`.
- Request body: JSON (`Content-Type: application/json`). Response: JSON, trừ ba ngoại lệ:
  `GET /api/checkpoints/{id}/etc` (file `application/gzip`), `GET /api/jobs/{id}/etc-diff/{path}`
  (`text/plain`) và `GET /api/jobs/{id}/log` (`text/plain`, tải về, 2.7).
- Thời điểm trong response: chuỗi ISO UTC `YYYY-MM-DDTHH:MM:SSZ`. Thời điểm gửi lên (`run_at`,
  `once_at`): ISO 8601; không có múi giờ = UTC (`models.as_utc`).
- Mọi response dưới `/api/` và `/openapi.json` có `Cache-Control: no-store`; mọi response HTTP có
  CSP, `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: same-origin`,
  `Permissions-Policy` (`app/main.py:SecurityHeadersMiddleware`).

### 1.2 Xác thực: cookie phiên

- `POST /api/login` đặt cookie **`ansipatch_session`**: token ngẫu nhiên 32 byte (urlsafe),
  `HttpOnly`, `SameSite=Lax`, `Path=/`, `Max-Age=43200` (12 h, không gia hạn trượt), `Secure` khi
  trình duyệt nói TLS với server (`auth.is_https`: scheme `https` hoặc `X-Forwarded-Proto: https`).
  Server chỉ lưu SHA-256 của token (`sessions.token_hash`).
- Mọi router trong `app/routes/` có dependency `auth.require_user` (`app/routes/__init__.py`). Router
  `auth` (`/api/login`, `/api/logout`, `/api/me`, `/api/password`) tự xử lý.
- Một tài khoản duy nhất `admin`. Lần chạy đầu tạo mật khẩu ngẫu nhiên, ghi vào
  **`<data_dir>/initial-password.txt`** (mode 0600) với `must_change = true`; console/journald chỉ in
  **đường dẫn** file, không in mật khẩu (2.7, review F-31). Đổi mật khẩu lần đầu thành công → file bị
  xoá. Quên mật khẩu: `python -m app.main reset-password` (ghi mật khẩu mới vào cùng file, xoá mọi
  phiên trong một transaction, lại `must_change = true`).

### 1.3 CSRF: header bắt buộc khi ghi

Mọi request **POST/PUT/DELETE** tới router có `require_user` (và `POST /api/password`) phải có header

```
X-Requested-With: ansipatch
```

thiếu/sai → **403** `{"detail": "missing X-Requested-With header"}` (`auth.require_user`). Form khác
site không đặt được header tuỳ ý nên đây là chốt CSRF rẻ. `GET/HEAD/OPTIONS` không cần.
`POST /api/login` và `POST /api/logout` **không** kiểm header này.

Thứ tự kiểm trong `require_user`: (1) cookie hợp lệ, nếu không → 401; (2) header CSRF với phương thức
ghi → 403; (3) `must_change` → 403 (trừ `/api/me`, `/api/password`, `/api/logout`).

### 1.4 Luồng `must_change`

1. `POST /api/login` → `{"username": "admin", "must_change": true}`.
2. Mọi endpoint khác (kể cả `GET /openapi.json`) → **403** `{"detail": "password change required"}`;
   WebSocket bị đóng 4401.
3. `POST /api/password` với `{"current_password", "new_password"}` (≥ 8 ký tự, khác mật khẩu cũ,
   khác tên user không phân biệt hoa thường) → `{"ok": true}`; `must_change = false`; mọi phiên
   **khác** của user bị xoá, phiên hiện tại giữ nguyên — cả hai trong **một transaction**
   (`db.change_password`, 2.7 review F-17), chỉ khi hash mật khẩu vẫn là hash vừa kiểm (đổi song song →
   409 `"the password was changed meanwhile - sign in again"`). Console WebSocket đang mở của các phiên bị
   xoá đóng 4401 trong ≤ 60 s (§5).

### 1.5 Lỗi

Thân lỗi luôn là `{"detail": ...}`:

- `HTTPException` của code: `detail` là **chuỗi** tiếng Anh dành cho người đọc, vd
  `{"detail": "host not found"}`.
- Lỗi kiểm dữ liệu của FastAPI/Pydantic (422): `detail` là **danh sách**
  `[{"type", "loc", "msg", "input", "ctx"?}]`; lỗi do validator của model có `msg` bắt đầu bằng
  `"Value error, "`. Ví dụ thật (POST `/api/jobs` với `{"kind": "scan", "params": {}}`):

  ```json
  {"detail": [{"type": "value_error", "loc": ["body", "params"],
               "msg": "Value error, select at least one host or group, or all hosts",
               "input": {}, "ctx": {"error": {}}}]}
  ```
- Riêng tìm gói (`/api/packages*`, `/api/hosts/{id}/packages*`) trả 422 với `detail` là chuỗi
  (`routes/packages._query`, `_history_name`).

| Mã | Nghĩa trong AnsiPatch |
|---|---|
| 200 / 201 | thành công; 201 cho endpoint tạo tài nguyên hoặc xếp hàng job |
| 400 | yêu cầu hợp lệ về cú pháp nhưng không thực hiện được: không host nào khớp, group chưa tạo, rollback không khả thi, file SSH key không có, mật khẩu hiện tại sai, archive `/etc` không dùng được, schedule chạy tay không tạo được job… |
| 401 | chưa đăng nhập / cookie hết hạn (`"not authenticated"`), hoặc sai user/mật khẩu khi login |
| 403 | thiếu `X-Requested-With: ansipatch`, hoặc đang `must_change` |
| 404 | tài nguyên không tồn tại (host, group, job, checkpoint, schedule, archive `/etc`, diff…) |
| 409 | xung đột trạng thái: tên host/group đã có; job đã kết thúc (cancel); host đang có job queued/running (sửa/xoá host, `/etc`, xoá snapshot fs); patch job đang chạy (rollback); kế hoạch rollback đã đổi so với preview (`fingerprint`, `detail` là **object** `{"error", "preview"}` — §2.5); mật khẩu bị đổi song song |
| 422 | body/query/path sai kiểu hoặc vi phạm ràng buộc của `app/models.py` (kể cả `kind`/`status` lạ ở `GET /api/jobs`, `ssh_common_args` ngoài allow-list, cron không bao giờ chạy) |
| 429 | login / đổi mật khẩu bị hãm (`auth.LoginThrottle`: IP bị khoá, quá 2 lượt đăng nhập đang xử lý từ một IP hoặc 20 trên toàn server), kèm header `Retry-After` (giây) |
| 500 | lỗi không lường trước (bug) |

### 1.6 OpenAPI / Swagger

Swagger UI và ReDoc **tắt** (`docs_url=None`, `redoc_url=None`: chúng tải asset từ CDN). Schema
OpenAPI có ở `GET /openapi.json` nhưng **cần đăng nhập** (`Depends(auth.require_user)`) và không bị
`must_change` chặn ngoại lệ. Lưu ý schema tự sinh chỉ khai báo 200/201/422; các mã khác nằm ở tài
liệu này.

### 1.7 Ví dụ curl

```bash
H=https://<host>
J=/tmp/ansipatch.cookies       # cookie jar
# chứng chỉ tự ký: dùng --cacert <ca.crt> (hoặc -k chỉ khi thử nghiệm)

# 1. đăng nhập (không cần X-Requested-With)
curl -sS --cacert ca.crt -c "$J" -H 'Content-Type: application/json' \
     -d '{"username": "admin", "password": "<password>"}' "$H/api/login"
# -> {"username":"admin","must_change":false}

# 2. tạo job scan cho mọi host
curl -sS --cacert ca.crt -b "$J" -H 'X-Requested-With: ansipatch' -H 'Content-Type: application/json' \
     -d '{"kind": "scan", "params": {"all_hosts": true}}' "$H/api/jobs"
# -> {"id": 57}   (HTTP 201)

# 3. theo dõi job (lặp tới khi status không còn queued/running)
curl -sS --cacert ca.crt -b "$J" "$H/api/jobs/57" | python3 -c 'import json,sys; j=json.load(sys.stdin); print(j["status"], j["summary"])'
curl -sS --cacert ca.crt -b "$J" "$H/api/jobs/57/events?after_id=0"     # log, phân trang bằng after_id

# 4. huỷ job
curl -sS --cacert ca.crt -b "$J" -X POST -H 'X-Requested-With: ansipatch' "$H/api/jobs/57/cancel"
# -> {"status": "canceling"} khi đang chạy, {"status": "canceled"} khi còn queued, 409 khi đã xong

# 5. đăng xuất
curl -sS --cacert ca.crt -b "$J" -X POST "$H/api/logout"
```

---

## 2. Bảng endpoint

Cột "Auth": `—` = không cần đăng nhập; `S` = cần phiên; `S+C` = cần phiên + header CSRF. Mọi endpoint
`S`/`S+C` còn có thể trả 401, 403 (`must_change`) và 422 (path param không phải số); các cột dưới chỉ
liệt kê mã **riêng** của endpoint. Chi tiết body model ở §3, hình dạng object ở §4.

### 2.1 Xác thực (`app/auth.py`)

| Method | Path | Auth | Body | Response | Mã |
|---|---|---|---|---|---|
| POST | `/api/login` | — | `LoginIn` | `{"username", "must_change": bool}` + cookie | 200; 401 sai user/mật khẩu (trả lời sau ≥ 1 s) hoặc `"the password was changed meanwhile - sign in again"` (mật khẩu đổi trong lúc đang kiểm, không tạo phiên); 429 IP bị khoá (`"too many failed sign-ins - try again in N s"`) hoặc quá nhiều lượt đang xử lý / đang bị làm chậm (`"too many sign-ins in progress - try again in 5 s"`), có `Retry-After`; 422 |
| POST | `/api/logout` | — | — | `{"ok": true}`; xoá phiên (nếu có) và cookie | 200 (luôn) |
| GET | `/api/me` | cookie | — | `{"username", "must_change"}` | 200; 401 |
| POST | `/api/password` | S+C (cho phép khi `must_change`) | `PasswordChangeIn` | `{"ok": true}` | 200; 400 `"current password is wrong"` (tính là một lần sai của IP), `"new password must differ from the current one"`, `"new password must not be the user name"`; 401; 403; 409 `"the password was changed meanwhile - sign in again"`; 429 IP bị khoá (`"too many failed attempts - try again in N s"`, `Retry-After`); 422 (`new_password` < 8) |

Hãm đăng nhập (`auth.LoginThrottle`, trong bộ nhớ, mất khi restart): theo **IP** — 5 lần sai liên
tiếp khoá IP 60 s, mỗi lần khoá tiếp theo gấp đôi (120, 240, 480, tối đa 900 s); theo **tên user** —
không bao giờ khoá, nhưng sau 5 lần sai liên tiếp (từ mọi IP) mọi lần đăng nhập với tên đó chờ
2, 4, 8, rồi 10 s trước khi kiểm mật khẩu; tối đa 20 lượt chờ cùng lúc (còn lại 429, `Retry-After: 5`).
Đăng nhập đúng xoá bộ đếm của IP và tên đó.

**Giới hạn đang xử lý** (2.7, review F-16): mỗi lượt đăng nhập lấy một "slot" **trước** khi băm mật
khẩu và giữ tới khi trả lời (kể cả 1 s chờ sau khi sai): tối đa **2** lượt cùng lúc cho một IP
(`MAX_INFLIGHT_PER_IP`) và **20** trên toàn server (`MAX_INFLIGHT_TOTAL`); vượt → 429 ngay,
`Retry-After: 5`, không băm. Khoá IP được kiểm lại sau khi chờ theo tên user. Trước 2.7, N request
song song từ một IP cùng qua kiểm khoá rồi mới ghi lỗi → N lần băm thay vì 5.
`POST /api/password` sai `current_password` cũng ghi một lần sai cho IP (cùng khoá với login, review F-35).

### 2.2 Host (`app/routes/hosts.py`, `app/routes/packages.py`)

| Method | Path | Auth | Body / Query | Response | Mã |
|---|---|---|---|---|---|
| GET | `/api/hosts` | S | — | `[Host]` (§4.1, có cờ `stale`/`unreachable`/`up_to_date`/`is_server`), sắp theo tên | 200 |
| POST | `/api/hosts` | S+C | `HostIn` | `Host` (có cờ tính toán như GET, từ 2.7) | 201; 400 `"unknown group(s): … - create them first (Hosts > Groups)"`; 409 `"a host named 'x' already exists"`; 422 |
| GET | `/api/hosts/{host_id}` | S | — | `Host` + `recent_jobs: [Job]` (≤ 10, mới nhất trước) + `fs_snapshot: HostFsSnapshot \| null` | 200; 404 `"host not found"` |
| PUT | `/api/hosts/{host_id}` | S+C | `HostIn` (thay toàn bộ, kể cả `groups`; `ssh_user` rỗng → setting `default_ssh_user`) | `Host` (có cờ tính toán, từ 2.7) | 200; 400 group chưa tạo; 404; 409 trùng tên hoặc host đang trong job queued/running (`"<host> is in job #N (kind, status) - wait until it finished or cancel it"`, 2.7 F-04); 422 |
| DELETE | `/api/hosts/{host_id}` | S+C | — | `{"ok": true}` | 200; 404; 409 host đang trong job queued/running (2.7 F-04) |
| GET | `/api/hosts/{host_id}/updates` | S | — | `[{"name", "current_version", "new_version", "repo", "is_security": bool}]`, update bảo mật trước, rồi theo tên | 200; 404 |
| POST | `/api/hosts/bulk-groups` | S+C | `BulkGroupsIn` | `{"hosts": <số id sau khử trùng>, "changed": <số host thực sự đổi>, "added": [str], "removed": [str]}` — tất cả hoặc không | 200; 400 group chưa tạo; 404 `"unknown host id(s): [..]"`; 422 |
| POST | `/api/hosts/import` | S+C | `HostImportIn` (inventory INI của Ansible) | `{"created": [tên], "updated": [tên], "skipped": [tên], "errors": [str], "groups_created": [str]}` — `[section]` tự tạo group còn thiếu | 200; 400 `"no hosts found in the inventory…"` hoặc `"inventory not imported: line N: …"` (vượt ngân sách mở rộng, không import gì — xem dưới); 422 |
| POST | `/api/hosts/{host_id}/fs-snapshot/remove` | S+C | `{"checkpoint_id": int}` (2.7 F-12: snapshot người dùng đã thấy) | `{"id": <job id>}` — tạo job **scan** có `params.fs_snapshot_remove = <job id của snapshot>` | 201; 404 `"host not found"` / `"this host has no AnsiPatch filesystem snapshot"`; 409 `"the host's snapshot changed (now job #N) - …"` / `"job #N (kind) is status on this host"`; 422 thiếu `checkpoint_id` |
| GET | `/api/hosts/{host_id}/packages` | S | query `q` (≤ 100, ≥ 2 ký tự sau khi làm sạch, glob `*` `?`), `limit` 1–1000 (200), `offset` ≥ 0 | `{"host_id", "last_pkg_sync_at", "total", "limit", "offset", "items": [{"name", "version", "arch", "new_version", "is_security": bool}]}` | 200; 404; 422 |
| GET | `/api/hosts/{host_id}/packages/{name}/history` | S | query `limit` 1–500 (500) | `{"host": {"id", "name", "pkg_mgr"}, "name": <tên gốc>, "current": [{"version", "arch"}], "pending": [{"name", "current_version", "new_version", "repo", "is_security"}], "last_pkg_sync_at", "events": [PackageEvent]}` | 200; 404; 422 `"invalid package name"` |

Import INI (`routes/hosts.parse_ini_inventory`): hiểu `[group]`, `[group:vars]`, `[all:vars]`
(`ansible_host`, `ansible_user`, `ansible_port` và dạng `ansible_ssh_*`), `host:port`, dải số
`web[01:03]`; bỏ qua `[x:children]`; dòng host có token không phải `key=value` bị từ chối cả dòng
(liệt kê trong `errors`). Host trùng tên: `update_existing = false` → `skipped`; `true` → cập nhật
address/user/port, **gộp** group, giữ `notes` (host đang trong job queued/running: bỏ qua, ghi vào
`errors`).

Ngân sách mở rộng (2.7, review F-21; `routes/hosts.range_count` tính **trước** khi mở rộng): một dòng
host tối đa **2** dải số và **5 000** tên; cả lần import tối đa **5 000** host (tên trùng tính một lần).
Vượt → 400 `"inventory not imported: line N: web[1:999999] expands to 999999 hosts - at most 5000 per
import"` (hoặc `"… 3 host ranges - at most 2 per line"`, `"… the import would hold more than 5000 hosts -
split it into several imports"`), không host nào được tạo.

### 2.3 Group (`app/routes/groups.py`)

| Method | Path | Auth | Body | Response | Mã |
|---|---|---|---|---|---|
| GET | `/api/groups` | S | — | `[Group]` (§4.6) theo tên | 200 |
| POST | `/api/groups` | S+C | `GroupIn` | `Group` | 201; 409 `"group 'x' already exists"` (không phân biệt hoa thường); 422 |
| PUT | `/api/groups/{group_id}` | S+C | `GroupIn` | `Group` — đổi tên lan sang `hosts.groups` và target của schedule; lịch sử job giữ tên cũ | 200; 404 `"group not found"`; 409; 422 |
| DELETE | `/api/groups/{group_id}` | S+C | — | `{"name", "hosts": <số host bị gỡ group>, "schedules": [{"id", "name"}], "ok": true}` — schedule trỏ group này **không** bị sửa, chỉ được liệt kê (và gắn `missing_groups`) | 200; 404 |

### 2.4 Gói (`app/routes/packages.py`)

| Method | Path | Auth | Query | Response | Mã |
|---|---|---|---|---|---|
| GET | `/api/packages` | S | `q` (≤ 100; rỗng = mọi gói trong scope; ≥ 2 ký tự `A-Za-z0-9.+_:~*?-`; hậu tố `:arch` bị bỏ; không có glob = tìm chuỗi con, có `*`/`?` = glob neo hai đầu), `scope` = `all` (mặc định) \| `installed` \| `pending` \| `security`, `limit` 1–500 (50), `offset` ≥ 0 | `{"query", "scope", "total", "limit", "offset", "items": [PackageItem], "hosts_total", "hosts_no_data": [{"id", "name", "last_scan_at"}]}` (`last_scan_at` từ 2.7: `null` = chưa scan lần nào) — khớp chính xác (không phân biệt hoa thường) xếp đầu | 200; 422 |
| GET | `/api/packages/{name}` | S | — | `{"name": <tên gốc>, "hosts": [PackageHost], "summary": {…}, "hosts_total", "hosts_no_data"}` (§4.7). Gói không có trên host nào → `hosts: []` (không 404) | 200; 422 `"invalid package name"` |
| GET | `/api/packages/{name}/history` | S | `limit` 1–500 (500) | `{"name", "limit", "events": [PackageEvent]}` trên mọi host | 200; 422 |

`hosts_no_data` = host chưa có inventory gói (`hosts.last_pkg_sync_at IS NULL`): **không biết**, không
phải "không cài".

### 2.5 Job, rollback, checkpoint (`app/routes/jobs.py`)

| Method | Path | Auth | Body / Query | Response | Mã |
|---|---|---|---|---|---|
| POST | `/api/jobs` | S+C | `JobIn` (`kind` = `scan` \| `patch` \| `reboot`) | `{"id"}` | 201; 400 `"no hosts match the selected targets"`; 422 |
| GET | `/api/jobs` | S | `limit` 1–500 (50), `offset` ≥ 0, `kind` ∈ `db.JOB_KINDS`, `status` ∈ `db.JOB_STATUSES` (giá trị khác → 422 từ 2.7, review F-35), `host_id`, `q` (≤ 100: chuỗi con của tên, không phân biệt hoa thường, hoặc id `12`/`#12`) | `[Job]` (§4.2) mới nhất trước; header `X-Total-Count` = số job khớp cùng bộ lọc (bỏ qua `limit`/`offset`; 2.7 Um-16) | 200; 422 |
| GET | `/api/jobs/{job_id}` | S | — | `JobDetail` (§4.3) | 200; 404 `"job not found"` |
| GET | `/api/jobs/{job_id}/events` | S | `after_id` ≥ 0 (0) | `[Event]` (`{"id", "ts", "host", "event_type", "task", "stdout"}`), tối đa 20 000 dòng có `id > after_id` — phân trang bằng id cuối | 200; 404 |
| GET | `/api/jobs/{job_id}/log` | S | — | `text/plain; charset=utf-8`, `Content-Disposition: attachment; filename="ansipatch-job-<id>.log"`: **toàn bộ** log, mỗi event một dòng `"<ts> <stdout>"`, đọc DB theo trang (`routes/jobs.EVENT_PAGE` = 2000), stream (2.7, review F-27) | 200; 404 |
| POST | `/api/jobs/{job_id}/cancel` | S+C | — | `{"status": "canceled"}` (job còn queued, huỷ ngay) hoặc `{"status": "canceling"}` (đang chạy; ansible-playbook dừng trong ~5 s, trạng thái cuối do `_finalize`) | 200; 404; 409 `"job #N already finished (status) - nothing to cancel"` |
| GET | `/api/jobs/{job_id}/rollback-preview` | S | `host_id` (lặp được: `?host_id=1&host_id=2`; không có = mọi host của job) | `RollbackPreview` (§4.5) có `fingerprint`/`fingerprint_fs` (null khi lọc `host_id`). **Có ghi DB**: hint `launchpad` | 200; 400 (không phải patch, dry run, không checkpoint, `host_id` không thuộc job); 404; 409 (patch job còn queued/running) |
| POST | `/api/jobs/{job_id}/rollback` | S+C | `RollbackIn` | không `run_at`: `{"id", "skipped": [{"host_name", "error"}]}`; có `run_at`: `{"schedule": Schedule}` (lịch một lần, kế hoạch được tính lại khi bắn) | 201; 400 (như preview, `"cannot roll back <host>: <lý do>; …"` khi danh sách host tường minh có host không đủ điều kiện, `"nothing to roll back in job #N…"`); 404; 409 (patch còn chạy; hoặc `fingerprint` lệch: `detail = {"error": "the rollback plan changed since the preview - check it again before starting", "preview": RollbackPreview}`, không tạo gì); 422 |
| GET | `/api/checkpoints/{checkpoint_id}/etc` | S | — | file `application/gzip`, tên `etc-<host>-job<job>-<ts_snapshot>.tar.gz` (chứa bí mật của host) | 200; 404 `"no /etc archive stored for this checkpoint"` |
| POST | `/api/checkpoints/{checkpoint_id}/etc-diff` | S+C | `EtcDiffIn` (**tuỳ chọn**, có thể không gửi body) | `{"id"}` — job `etc-diff`, `source_job_id` = patch job của checkpoint | 201; 404 `"checkpoint not found"` / không có archive / `"the checkpoint's host was deleted from AnsiPatch"`; 409 host có job queued/running; 422 |
| POST | `/api/checkpoints/{checkpoint_id}/etc-restore` | S+C | `EtcRestoreIn` | `{"id"}` — job `etc-restore` | 201; 400 `"checkpoint /etc archive: …"`, `"cannot restore: <file>: not in the checkpoint archive; …"` (file phải là file thường trong archive); 404; 409; 422 |
| GET | `/api/jobs/{job_id}/etc-diff/{path}` | S | `path` = đường dẫn entry, vd `etc/ssh/sshd_config` (có `/`) | `text/plain`: unified diff (`checkpoint/<path>` → `live/<path>`) | 200; 404 `"not an /etc compare job"` / `"no diff stored for this file (binary, too large, unchanged, or not compared)"` |

Điều kiện rollback (`rollback.rollback_availability`, `_host_entry`): job nguồn là `patch`, không dry
run, không còn queued/running, có checkpoint. Theo host: host còn tồn tại, có checkpoint, `pkg_mgr`
là `apt` (chỉ Ubuntu, arch `amd64`/`i386`) hoặc `dnf`, còn ít nhất một gói `downgrade`/`reinstall`.
`method = "fs"` dùng điều kiện riêng `fs.available` (§4.5).

**Ràng buộc với preview** (2.7, review F-22): UI gửi `fingerprint` (method `packages`) hoặc
`fingerprint_fs` (method `fs`) của preview người dùng đã duyệt. Server dựng lại preview **của cả job**
(không lọc host), so `rollback.plan_fingerprint`; khác → 409 kèm preview mới. Fingerprint packages =
sha256 trên (method, `exclude_patterns`, theo từng host: `host_id`, tên, `eligible`, `refused`, mọi item
`name`/`action`/`from`/`to`); fingerprint fs = (method, theo host: `fs.available`, `fs.snapshot`,
`fs.type`). Snapshot ID, cảnh báo, kết quả Launchpad **không** tính (có thể đổi giữa hai lần preview mà
không đổi việc sẽ làm). Không gửi `fingerprint` = hành vi cũ (lập kế hoạch lại khi POST). Host đã đổi
gói **sau** preview vẫn được helper chặn (`drifted`, §7.2).

### 2.6 Schedule (`app/routes/schedules.py`)

| Method | Path | Auth | Body | Response | Mã |
|---|---|---|---|---|---|
| GET | `/api/schedules` | S | — | `[Schedule]` (§4.4) theo tên | 200 |
| POST | `/api/schedules` | S+C | `ScheduleIn` | `Schedule` | 201; với `kind = rollback` và `enabled`: 400/404/409 như rollback (`check_rollback_schedule`, kiểm **ngay** rằng rollback khả thi); 422 (kể cả cron không chạy lần nào trong 5 năm: `"this schedule never runs (no run time in the next 5 years)"`, UI test B-10) |
| PUT | `/api/schedules/{schedule_id}` | S+C | `ScheduleIn` (thay toàn bộ; `last_error` bị xoá) | `Schedule` | 200; 404 `"schedule not found"`; 400/404/409 (rollback); 422 (như POST) |
| DELETE | `/api/schedules/{schedule_id}` | S+C | — | `{"ok": true}` | 200; 404 |
| POST | `/api/schedules/{schedule_id}/run` | S+C | — | `{"id"}` — bắn ngay (kể cả schedule cron đang tắt); lịch một lần bị tắt sau đó | **201** (từ 2.7, như mọi endpoint tạo job — review F-35); 404; 400 với `last_error` (`"no host matches the schedule's targets"`, lý do rollback…); 409 job trước của schedule còn queued/running, schedule đang được bắn, hoặc lịch một lần đã chạy/đã tắt (2.7 F-13/F-15) |
| POST | `/api/schedules/preview` | S+C | `CronPreviewIn` | `{"valid": true, "error": null, "next_runs": [3 thời điểm ISO UTC]}` hoặc `{"valid": false, "error": "invalid cron expression: …" \| "this schedule never runs (no run time in the next 5 years)", "next_runs": []}` | 200 (kể cả cron sai); 422 (`cron` > 100) |

Cron: 5 trường `phút giờ ngày tháng thứ`, thứ theo cron chuẩn (0 và 7 = Chủ nhật, tên `sun`…`sat`,
dải, danh sách, bước); **không** giới hạn đồng thời ngày-trong-tháng và thứ (`scheduler.to_trigger`);
phải có ít nhất một lần chạy trong 5 năm tới (`scheduler.validate_cron`, `NEVER_HORIZON`: `0 6 31 2 *`
bị từ chối, `0 6 29 2 *` — 4 năm một lần — được nhận).
Giờ là giờ địa phương của server; `next_run_at`/`next_runs` trả về theo UTC.

### 2.7 Settings, system, dashboard

| Method | Path | Auth | Body | Response | Mã |
|---|---|---|---|---|---|
| GET | `/api/settings` | S | — | object đủ 15 khoá (`db.SETTING_DEFAULTS` trộn giá trị đã lưu) — xem DATABASE.md §3.11 | 200 |
| PUT | `/api/settings` | S+C | `SettingsIn` (cập nhật **từng phần**: chỉ khoá khác `null`) | object settings đầy đủ sau khi lưu | 200; 400 `"SSH key file not found on the AnsiPatch server: <path>"`; 422 (khoá lạ, ngoài khoảng, `ssh_common_args` ngoài allow-list — §3) |
| GET | `/api/system` | S | — | `{"version", "python", "data_dir", "ansible_runner", "ansible_core", "ansible_playbook", "local_addresses"}` (phiên bản gói, `null` nếu thiếu; `ansible_playbook` = đường dẫn tìm được hoặc `null`; `local_addresses` = IPv4/IPv6 của server, từ `ip -json addr` hoặc phân giải hostname, cache 5 phút — `app/netinfo.py`, 2.7 UM-5) | 200 |
| GET | `/api/dashboard` | S | — | `Dashboard` (§4.8) | 200 |

### 2.8 Ngoài `/api`

| Method | Path | Auth | Ghi chú |
|---|---|---|---|
| GET | `/` | — | `static/index.html` (thay `__ANSIPATCH_VERSION__` để bust cache), `Cache-Control: no-cache` |
| GET | `/static/*` | — | file tĩnh, `Cache-Control: no-cache` + ETag |
| GET | `/openapi.json` | S | §1.6 |
| WS | `/ws/jobs/{job_id}` | cookie + Origin | §5 |

---

## 3. Request model (`app/models.py`)

Model có `extra="forbid"` từ chối khoá lạ (422): `HostIn`, `GroupIn`, `BulkGroupsIn`, `JobParams`,
`RollbackParams`/`RollbackIn`, `ScheduleIn`, `EtcDiffIn`/`EtcRestoreIn`, `SettingsIn`. Không forbid:
`LoginIn`, `PasswordChangeIn`, `HostImportIn`, `JobIn` (lớp ngoài), `CronPreviewIn`.

Regex dùng chung: `HOST_NAME_RE = ^[A-Za-z0-9][A-Za-z0-9._-]{0,62}$`,
`GROUP_RE = ^[A-Za-z0-9_][A-Za-z0-9_.-]{0,62}$`, `ADDRESS_RE = ^[A-Za-z0-9.:_\[\]%-]{1,253}$`,
`SSH_USER_RE = ^[A-Za-z0-9_][A-Za-z0-9_.-]{0,31}$`, `PACKAGE_RE = ^[A-Za-z0-9][A-Za-z0-9.+_:~-]{0,199}$`.
Tên job/schedule qua `jobnames.clean_name`: trim + gộp khoảng trắng, rỗng → `null`, > 100 ký tự → 422.

| Model | Trường | Kiểu | Mặc định | Ràng buộc / làm sạch |
|---|---|---|---|---|
| `LoginIn` | `username` | str | bắt buộc | ≤ 100 |
| | `password` | str | bắt buộc | ≤ 500 |
| `PasswordChangeIn` | `current_password` | str | bắt buộc | ≤ 500 |
| | `new_password` | str | bắt buộc | 8–500 |
| `HostIn` | `name` | str | bắt buộc | trim, `HOST_NAME_RE` |
| | `address` | str | bắt buộc | trim, `ADDRESS_RE` (hostname/IPv4/IPv6) |
| | `ssh_user` | str \| null | `null` | trim; rỗng/`null` → setting `default_ssh_user`; `SSH_USER_RE` |
| | `ssh_port` | int | 22 | 1–65535 |
| | `groups` | [str] | `[]` | `clean_groups`: trim, chữ thường, bỏ rỗng/trùng, `GROUP_RE`; phải là group đã tạo (400) |
| | `notes` | str | `""` | ≤ 2000 |
| `GroupIn` | `name` | str | bắt buộc | ≤ 200 trước khi làm sạch; trim, chữ thường, `GROUP_RE` |
| | `description` | str | `""` | ≤ 500; gộp khoảng trắng |
| `BulkGroupsIn` | `hosts` | [int] | bắt buộc | 1–10 000 phần tử, khử trùng |
| | `add`, `remove` | [str] | `[]` | `clean_groups`; ít nhất một trong hai khác rỗng; không group nào vừa add vừa remove |
| `HostImportIn` | `content` | str | bắt buộc | ≤ 1 000 000 ký tự (nginx giới hạn body 2 MB) |
| | `update_existing` | bool | `false` | |
| | `group` | str \| null | `null` | group thêm cho mọi host được import (`clean_groups`) |
| `JobIn` | `kind` | `"scan"` \| `"patch"` \| `"reboot"` (`db.FORM_JOB_KINDS`) | bắt buộc | rollback/`/etc` có endpoint riêng |
| | `params` | `JobParams` | bắt buộc | |
| | `name` | str \| null | `null` | `clean_name`; `null` → tự sinh (`jobnames.auto_job_name`) |
| `JobParams` | `hosts` | [int] | `[]` | id host; id không tồn tại bị bỏ qua lặng lẽ |
| | `groups` | [str] | `[]` | `clean_groups` |
| | `all_hosts` | bool | `false` | ít nhất một trong `all_hosts`/`hosts`/`groups` |
| | `mode` | `"all"` \| `"security"` \| `"packages"` | `"security"` | chỉ patch |
| | `packages` | [str] | `[]` | trim, `PACKAGE_RE`, khử trùng; patch `mode = packages` cần ≥ 1; bị xoá khi mode khác |
| | `autoremove` | bool | `false` | chỉ patch |
| | `reboot` | `"never"` \| `"if-required"` \| `"always"` | `"never"` | chỉ patch |
| | `serial` | int | 1 | 1–100: số host chạy song song (patch/reboot) |
| | `dry_run` | bool | `false` | chỉ patch |
| | `force` | bool | `false` | chỉ reboot: `true` = reboot **mọi** host của target; `false` = playbook kiểm từng host lúc chạy, host không cần reboot bị bỏ qua (`skipped`). Kind khác bỏ qua (không lưu vào `params`) |
| `RollbackIn` (kế thừa `RollbackParams`) | `hosts` | [int] | `[]` | rỗng = mọi host đủ điều kiện; có danh sách = **tất cả** phải đủ điều kiện (400) |
| | `dry_run` | bool | `false` | apt: tải `.deb` thật (`--download-only`) |
| | `restart_services` | bool | `true` | needrestart / needs-restarting sau khi hạ bản |
| | `reboot` | `"never"` \| `"if-required"` \| `"always"` | `"never"` | |
| | `serial` | int | 1 | 1–100 |
| | `method` | `"packages"` \| `"fs"` | `"packages"` | `fs` = merge snapshot filesystem của checkpoint rồi reboot |
| | `allow_drift` | bool | `false` | 2.7 (F-22), **chỉ API** (UI chưa có): rollback cả host có gói đã đổi sau patch (bản đang cài khác cả `from` lẫn đích); mặc định helper từ chối host đó. Chỉ lưu vào `params` khi `true` |
| | `name` | str \| null | `null` | `clean_name` |
| | `run_at` | datetime \| null | `null` | tương lai, ≤ 366 ngày (`check_once_at`); có → tạo schedule một lần thay vì chạy ngay |
| | `fingerprint` | str \| null | `null` | 64 ký tự hex: `fingerprint`/`fingerprint_fs` của preview đã duyệt (2.7 F-22); lệch → 409 + preview mới; không lưu vào `params` |
| `ScheduleIn` | `name` | str | bắt buộc | 1–1000 trước khi làm sạch, ≤ 100 sau `clean_name`, không rỗng |
| | `kind` | `"scan"` \| `"patch"` \| `"reboot"` \| `"rollback"` (`db.SCHEDULE_KINDS`) | bắt buộc | |
| | `cron` | str \| null | `null` | ≤ 100; gộp khoảng trắng; `validate_cron` (cú pháp + có lần chạy trong 5 năm) |
| | `once_at` | datetime \| null | `null` | **đúng một** trong `cron`/`once_at`; `enabled = true` → tương lai, ≤ 366 ngày; `enabled = false` → chấp nhận thời điểm đã qua |
| | `source_job_id` | int \| null | `null` | ≥ 1; **chỉ** và **bắt buộc** với `rollback` |
| | `params` | object | `{}` | rollback: `RollbackParams`; khác: `JobParams` + `check_kind` → lưu `for_kind(kind)` |
| | `enabled` | bool | `true` | |
| | (ràng buộc) | | | `rollback` phải có `once_at` + `source_job_id` (rollback chỉ chạy một lần) |
| `EtcDiffIn` | `name` | str \| null | `null` | `clean_name` |
| `EtcRestoreIn` | `name` | str \| null | `null` | `clean_name` |
| | `files` | [str] | bắt buộc | 1–2000; mỗi phần tử qua `etcdiff.member_name_problem` (tương đối, dưới `etc/`, không `..`/NUL, ≤ 4096 ký tự; dấu `\` được nhận từ 2.7 — tên unit systemd như `dev-virtio\x2dports-…`), khác `"etc"`; khử trùng; 422 nêu lý do (`"invalid path 'var/x': outside etc/ - …"`) |
| `CronPreviewIn` | `cron` | str | bắt buộc | ≤ 100 |
| `SettingsIn` | (15 khoá) | xem DATABASE.md §3.11 | `null` = không đổi | khoảng cho phép theo `Field(ge, le)`; `rollback_exclude` qua `rollback.validate_exclude`; `default_ssh_user` theo `SSH_USER_RE` (chuỗi rỗng bị từ chối); `ssh_common_args` qua `models.check_ssh_common_args` (2.7 F-30): chỉ token `-o Key=Value` / `-oKey=Value`, `Key` (không phân biệt hoa thường) thuộc `SSH_OPTION_KEYS` = StrictHostKeyChecking, UserKnownHostsFile, ConnectTimeout, ConnectionAttempts, ServerAliveInterval, ServerAliveCountMax, ProxyJump, Port, IdentitiesOnly, PreferredAuthentications, PubkeyAcceptedAlgorithms, HostKeyAlgorithms, KexAlgorithms, Ciphers, MACs, LogLevel, ControlMaster, ControlPath, ControlPersist; token khác (`-o ProxyCommand=…`, `-F …`) → 422 nêu token. Chuỗi rỗng hợp lệ |

Ví dụ body:

```jsonc
// POST /api/jobs - patch hai gói, thử trước
{"kind": "patch", "name": "OpenSSL hotfix",
 "params": {"groups": ["web"], "mode": "packages", "packages": ["openssl", "libssl3t64"],
            "reboot": "if-required", "serial": 2, "dry_run": true}}

// POST /api/jobs/42/rollback - hẹn giờ, chỉ host 3, bằng snapshot filesystem
{"hosts": [3], "method": "fs", "run_at": "2026-12-01T19:00:00Z"}

// POST /api/schedules - patch bảo mật tối Chủ nhật
{"name": "Weekly security patch", "kind": "patch", "cron": "0 2 * * 0",
 "params": {"groups": ["lab"], "mode": "security", "reboot": "if-required"}}
```

---

## 4. Hình dạng object trả về

### 4.1 `Host`

Từ `db._HOSTS_SQL` + `_host_out` + `routes/hosts.annotate` (mọi response trả host, kể cả POST/PUT từ 2.7):

| Khoá | Kiểu | Ghi chú |
|---|---|---|
| `id`, `name`, `address`, `ssh_user`, `ssh_port`, `notes` | | như cột DB |
| `groups` | [str] | |
| `os`, `kernel`, `pkg_mgr` | str \| null | |
| `last_scan_at`, `last_seen_ok`, `last_contact_at`, `last_pkg_sync_at` | str \| null | |
| `last_contact_ok` | bool \| null | null = chưa từng liên lạc |
| `last_error` | str \| null | |
| `reboot_required` | bool | |
| `updates_total`, `updates_security` | int | |
| `stale` | bool | chưa scan hoặc scan cũ hơn `stale_days` |
| `unreachable` | bool | `last_contact_ok is False` |
| `up_to_date` | bool | đã scan và `updates_total == 0` |
| `is_server` | bool | 2.7 (UM-5): `address` (IP, hoặc tên phân giải bằng `getaddrinfo`, tối đa 5 s, cache 5 phút theo address; lỗi = `false`) là một trong `local_addresses` của chính server AnsiPatch — reboot/patch host này giết job đang chạy nó |

`GET /api/hosts/{id}` thêm `recent_jobs: [Job]` và `fs_snapshot`:

```json
{"checkpoint_id": 77, "job_id": 42, "created_at": "2026-11-26T08:00:05Z", "name": "ansipatch-42",
 "type": "lvm-thin", "vg": "ubuntu-vg", "lv": "ubuntu-lv", "subvol": null, "size_bytes": 32212254720,
 "boot_separate": true, "kernel": "6.8.0-88-generic"}
```

(`null` khi host không có snapshot AnsiPatch còn hiệu lực — `routes/hosts.fs_snapshot_out`.)

### 4.2 `Job` (danh sách)

Từ `db._JOBS_SQL` + `_job_out`:

| Khoá | Kiểu | Ghi chú |
|---|---|---|
| `id`, `kind`, `name`, `status`, `trigger` | | `trigger` = `manual` \| `schedule:<tên>` \| `auto:rescan` (job "Rescan after interrupted job #N" do runner tự xếp — ARCHITECTURE.md §5.5) |
| `created_at`, `started_at`, `finished_at` | str \| null | |
| `params` | object | DATABASE.md §3.4.1 |
| `summary` | object | DATABASE.md §3.4.2 (`{}` khi chưa xong) |
| `source_job_id` | int \| null | |
| `cleanup_pending` | bool | |
| `host_count`, `failed_count` | int | |
| `waiting`, `waiting_for` | bool, `[{"job_id", "host"}]` | 2.7 (F-03): job `queued` đang chờ host bận (chỉ `GET /api/jobs`) |

`status`: `queued`, `running`, `success`, `partial`, `failed`, `canceled`.

### 4.3 `JobDetail` (`GET /api/jobs/{id}`)

`Job` + :

| Khoá | Có khi | Hình dạng |
|---|---|---|
| `hosts` | luôn | `[JobHost]` theo tên host: `{"id", "job_id", "host_id" (null nếu host đã xoá), "host_name", "status", "error", "changed_pkgs", "result", "recap", "plan"}` — xem DATABASE.md §3.5 (với `etc-diff`, `result.diffs` bị bỏ). Từ 2.7: `result.snapshots_used` (rollback), `result.fs_removed` (scan), `result.fs_verified` (rollback `fs`), `result.failed` (etc-restore dừng giữa chừng); `changed_pkgs` = điều host **thật sự** báo (dry run thất bại → `[]`) |
| `waiting_for` | luôn | 2.7 (F-03): `[{"job_id", "host"}]` khi job `queued` đang chờ host bận; `[]` khác |
| `canceling` | luôn | bool: user đã yêu cầu cancel, job còn đang dừng |
| `checkpoints` | `patch` | `[Checkpoint]`: `{"id", "job_id", "host_id", "host_name", "created_at", "ts_snapshot", "pkg_mgr", "os", "codename", "arch", "pkg_count", "kernels": [str], "running_kernel", "etc_archive_path", "etc_archive_size", "has_etc_archive": bool, "fs_snapshot": object \| null}` (không có manifest). Với snapshot còn live, `fs_snapshot` thêm `current` (bool: vẫn là snapshot hiện tại của host) và `replaced_by` (job id \| null) |
| `rollbacks` | `patch` | `[JobLink]` các rollback của job này, mới nhất trước |
| `rollback_available`, `rollback_reason` | `patch` | bool, str \| null |
| `source_job` | `rollback`, `etc-diff`, `etc-restore` | `JobLink` \| null |

`JobLink` = `{"id", "name", "kind", "status", "created_at", "finished_at", "dry_run": bool}`.

`summary.cleanup` (2.7, F-25) = `{"done": [host], "failed": {host: lý do}, "attempts": n, "gave_up"?: true}`
khi đã có lần dọn `cleanup.yml` — xem DATABASE.md §3.4.2.

Job `reboot` đã xong: `summary.rebooted` = [tên host đã reboot], `summary.skipped` = [tên **mọi** host bị bỏ
qua], `summary.unknown` = [tên host bị bỏ qua vì **không kiểm được** — `reason` "cannot tell if a reboot is
needed"; cũng nằm trong `skipped`] (đều đã sắp xếp), `summary.force` = bool. Job reboot từ bản cũ không có
các khoá này (UI coi như rỗng; thiếu `unknown` = mọi host skipped là "no reboot required").

### 4.4 `Schedule`

`{"id", "name", "cron" ("" với lịch một lần), "kind", "params", "enabled": bool, "last_run_at",
"last_job_id", "once_at", "source_job_id", "last_error", "next_run_at", "missing_groups": [str]}` —
`next_run_at` lấy từ APScheduler (null khi tắt / đã bắn); `missing_groups` = group trong
`params.groups` không còn tồn tại (`routes/schedules.schedule_out`).

### 4.5 `RollbackPreview`

`rollback.build_preview`:

```json
{
  "source_job": {"id": 42, "kind": "patch", "status": "success", "created_at": "…", "finished_at": "…", "params": {}},
  "exclude_patterns": ["postgresql*", "mysql*", "mariadb*"],
  "warnings": ["Maintainer scripts are not reversed: …"],
  "fs_warning": "Filesystem snapshot rollback: everything written on the root filesystem since the checkpoint is lost …",
  "hosts": [ {
      "host_id": 3, "host_name": "web1", "job_status": "changed", "pkg_mgr": "apt", "os": "Ubuntu 24.04.3 LTS",
      "method": "packages", "eligible": true, "refused": false, "error": null, "warnings": [],
      "items": [ {"name": "curl", "from": "8.5.0-2ubuntu10.16", "to": "8.5.0-2ubuntu10.15", "action": "downgrade",
                  "reason": null, "snapshot": "20251001T062640Z", "snapshot_source": "install-time",
                  "installed_at": "2025-10-01T06:26:40Z", "auto": false} ],
      "counts": {"downgrade": 1, "reinstall": 0, "excluded": 0, "kernel": 0, "new": 0, "invalid": 0},
      "snapshots": ["20251001T062640Z"],
      "checkpoint": {"id": 77, "created_at": "…", "ts_snapshot": "20261126T080000Z", "pkg_count": 812,
                     "kernels": ["6.8.0-88-generic"], "running_kernel": "6.8.0-88-generic",
                     "has_etc_archive": true, "etc_archive_size": 581234},
      "fs": {"available": true, "reason": null, "snapshot": "ansipatch-42", "type": "lvm-thin",
             "boot_separate": true, "kernel_at_checkpoint": "6.8.0-88-generic", "other_mounts": [], "replaced_by": null}
  } ],
  "eligible_hosts": [3],
  "eligible_hosts_fs": [3],
  "fingerprint": "5f0c…(64 hex)",
  "fingerprint_fs": "9a17…(64 hex)"
}
```

- `refused = true` + `error`: host không thể rollback (bị xoá, không checkpoint, OS/arch không hỗ trợ).
- `eligible = false`, `refused = false`, `error` khác null: không còn gì để rollback.
- Item: xem DATABASE.md §3.5.4. `warnings` cấp preview: bộ cảnh báo apt và/hoặc dnf theo loại host.
- `fingerprint` / `fingerprint_fs` (2.7, F-22): gửi lại trong `POST /rollback` (§2.5); `null` khi
  preview lọc theo `host_id`.
- `fs.reason` (2.7, F-33): lý do lưu trong checkpoint (vd `"LVM: only 0.5 GiB free in VG …"`,
  `"filesystem snapshot failed: …"`) thay vì `"filesystem snapshots are off or this was a dry run"`.

### 4.6 `Group`

`{"id", "name", "description", "created_at", "host_count": int, "schedules": [{"id", "name"}]}`.

### 4.7 Gói

`PackageItem` (`GET /api/packages`):

| Khoá | Ghi chú |
|---|---|
| `name` | tên gốc (không `:arch`/`.arch`) |
| `installed_hosts` | số host đã cài |
| `version_count` | số phiên bản khác nhau đang cài |
| `pending_hosts`, `security_hosts` | số host có update chờ / update bảo mật |
| `versions`, `new_versions` | `[{"version", "hosts"}]` sắp giảm dần theo phiên bản |
| `max_new_version` | str \| null (so chéo mọi distro — UI 2.7 không dùng nữa, giữ để tương thích) |
| `pending_versions` | 2.7 (B-3): `[{"release", "pkg_mgr", "newest", "hosts"}]` — bản chờ mới nhất **trong từng bản phát hành OS** (`packages.os_release`: "Ubuntu 24.04", "AlmaLinux 8", "Debian GNU/Linux 13"; OS không đọc được → `pkg_mgr`), nhiều host trước |

`PackageHost` (`GET /api/packages/{name}`): `{"host_id", "host_name", "groups", "pkg_mgr", "os",
"last_pkg_sync_at", "last_scan_at", "stale", "has_inventory", "installed": [{"version", "arch"}],
"pending": [{"name", "current_version", "new_version", "repo", "is_security"}], "installed_version",
"pending_new_version", "is_security", "repo"}`; `summary` = `{"installed_hosts", "pending_hosts",
"security_hosts", "versions", "new_versions", "max_new_version", "pending_versions"}` (`pending_versions` như `PackageItem`, 2.7).

`PackageEvent` (`packages.package_history`, mới nhất trước):
- patch/rollback (không tính dry run): `{"at", "kind": "patch"|"rollback", "job_id", "job_name", "host_id",
  "host_name", "package", "from", "to", "host_status"}` (`to = null`: gỡ; `from = null`: mới cài);
- checkpoint: `{"at", "kind": "checkpoint", "job_id", "checkpoint_id", "host_id", "host_name", "package", "version"}`.

### 4.8 `Dashboard`

```json
{
  "tiles": {"hosts": 12, "up_to_date": 7, "with_security": 3, "security_updates": 18, "pending_updates": 64,
            "reboot_required": 2, "stale": 1, "unreachable": 0, "jobs_running": 1, "jobs_queued": 0},
  "stale_days": 7,
  "last_problem_job": {"id": 51, "kind": "patch", "status": "partial", "name": "Security patch · lab"},
  "attention": [{"id": 3, "name": "web1", "updates_security": 5, "reboot_required": true, "stale": false}],
  "attention_total": 13,
  "updates_by_host": [{"id": 3, "name": "web1", "total": 20, "security": 5}],
  "job_history": [{"date": "2026-11-16", "success": 3, "partial": 0, "failed": 1, "canceled": 0}],
  "recent_jobs": [{"id": 57, "kind": "scan", "status": "success", "name": "Scan · all hosts"}]
}
```

(Ví dụ rút gọn: `last_problem_job` và phần tử `recent_jobs` là `Job` đầy đủ §4.2, phần tử `attention`
là `Host` đầy đủ §4.1.) `attention` = tối đa 10 host có update bảo mật, cần reboot, unreachable hoặc
stale, xếp theo nhóm trước (2.8, UM-2): unreachable → có update bảo mật (số bản giảm dần) → cần reboot →
stale; cùng nhóm thì tổng số update giảm dần rồi theo tên. `attention_total` = tổng số host cần chú ý
(lớn hơn số phần tử `attention` khi danh sách bị cắt ở 10);

`job_history` có đúng 14 ngày theo **giờ địa phương** của server, cũ nhất trước; `updates_by_host`
≤ 20 host có update; `last_problem_job` = job `failed`/`partial` có id lớn nhất hoặc null.

---

## 5. WebSocket `/ws/jobs/{job_id}`

Console trực tiếp của một job (`app/routes/jobs.py:job_stream`). Không nằm dưới `/api`, không đi qua
`require_user`; endpoint tự kiểm.

**Xác thực và Origin**

- Cookie `ansipatch_session` hợp lệ, user không ở `must_change`.
- Header `Origin` (nếu có) phải cùng `netloc` với header `Host` — `urlparse(origin).netloc == Host`,
  so sánh chuỗi chính xác, kể cả cổng (`_same_origin`). Không có `Origin` (client không phải trình
  duyệt) → cho qua. Đây thay cho header CSRF (trình duyệt không đặt được header tuỳ ý cho WebSocket).
- Sai một trong các điều trên → đóng mã **4401**; job không tồn tại → **4404**. Từ 2.7 (review F-34)
  server `accept()` **rồi** mới đóng với mã đó, nên trình duyệt nhận đúng 4401/4404 (trước đó close
  trước `accept()` thành HTTP 403 với uvicorn, trình duyệt chỉ thấy 1006). UI: 4401 → form đăng nhập
  ("Your session has expired").
- Trong lúc mở, phiên được **kiểm lại mỗi 60 s** (`routes/jobs.WS_REVALIDATE_S`, review F-18), kể cả
  khi không có thông điệp: logout, đổi mật khẩu (xoá phiên khác), hết hạn → đóng **4401**.

**Luồng**

1. `accept()`, đăng ký hàng đợi của `EventHub` **trước** khi replay (không rơi sự kiện ở giữa).
2. **Replay**: gửi **mọi** dòng `job_events` đã lưu dạng `event`, đọc theo trang `after_id`
   (`EVENT_PAGE` = 2000) tới hết (2.7, F-27; trước đó cắt ở 20 000).
3. Gửi một thông điệp `job` với trạng thái + summary hiện tại. Job đã kết thúc → server đóng socket.
4. **Live**: chuyển tiếp thông điệp từ hub; bỏ `event` có `id` ≤ id cuối đã gửi; sau thông điệp
   `job` có trạng thái kết thúc (không phải `queued`/`running`) → server đóng (mã 1000).
5. Client ngắt → server huỷ đăng ký, đóng.

Hàng đợi mỗi client tối đa `EventHub.QUEUE_SIZE` = 20 000 thông điệp. Client chậm (2.7, F-27): khi đầy,
hub **xoá phần tồn** của client đó rồi đặt `{"type": "gap"}` + thông điệp mới; socket nhận `gap` thì
gửi lại từ DB mọi `event` sau id cuối đã gửi, chuyển tiếp `gap` cho client, đọc lại trạng thái job (gửi
`job` cuối nếu job đã xong — thông điệp kết thúc có thể đã bị xoá). Không còn mất thông điệp im lặng.

**Ba loại thông điệp** (server → client, JSON):

| `type` | Khoá | Phát từ |
|---|---|---|
| `event` | `id`, `ts`, `host` (null = cấp job), `event_type`, `task`, `stdout` | replay; `JobRunner.log_event` (mọi dòng log mới) |
| `host` | `host`, `status` (`running`, `ok`, `changed`, `failed`, `canceled`), `error` (có thể `null`; **vắng** khi chỉ đổi sang `running`) | `JobContext._set`, `JobRunner._finalize` |
| `job` | `status`, `summary` (vắng ở thông điệp `running` lúc bắt đầu và `canceled` khi huỷ job queued) | replay bước 3; `_prepare` (`running`); `cancel` (`canceled`); `_finalize` (trạng thái cuối + summary) |
| `gap` | — | 2.7: hub đã xoá thông điệp của client chậm; các `event` bị lỡ đã được gửi lại ngay trước đó; client nên tải lại trạng thái job (`GET /api/jobs/{id}`) |

Client gửi gì lên cũng bị bỏ qua (server chỉ đọc để phát hiện ngắt kết nối).

**nginx** (`deploy/nginx/ansipatch.conf`): location `/ws/` riêng với `proxy_http_version 1.1`,
`Upgrade $http_upgrade`, `Connection "upgrade"`, `Host $http_host` (giữ nguyên `host:port` để so với
Origin), `X-Forwarded-Proto https`, `proxy_read_timeout`/`proxy_send_timeout 3600s` (job dài, console
có thể im lặng lâu). CSP `connect-src 'self'` cho phép `wss://` cùng origin.

---

## 6. Hợp đồng marker `ANSIPATCH_RESULT`

### 6.1 Cách server đọc marker

- Helper (`ansible/files/ansipatch_helper.py:emit`) in **một dòng**:
  `ANSIPATCH_RESULT {json compact, sort_keys}`. Lỗi nặng: helper thoát rc=2 + thông điệp stderr → task
  Ansible fail → host `failed` với `"<task>: <thông điệp>"`.
- Runner xét sự kiện **`runner_on_ok`** (`JobContext._handle`); `find_marker`/`extract_marker` tìm lần
  lượt trong `res.stdout`, `res.stdout_lines` (nối dòng, ≤ 100 000 dòng), `res.msg`, `stdout` của sự
  kiện; `parse_marker` lấy dòng **đầu tiên** chứa `ANSIPATCH_RESULT` mà phần sau là JSON object hợp lệ.
  Ngoại lệ (2.7, F-26): job `etc-restore` còn đọc marker của **`runner_on_failed`** (restore dừng giữa
  chừng vẫn báo file đã ghi).
- Giới hạn (2.7, review F-20): payload marker > `MAX_MARKER_BYTES` (4 MB) **không** được `json.loads` —
  bỏ qua kèm dòng log `"[host] warning: result marker of N characters (limit …) ignored"`; mỗi event lưu
  ≤ `MAX_EVENT_STDOUT` (64 KB ký tự, phần thừa ghi `"... [N more characters not stored]"`); mỗi lần chạy
  lưu ≤ `MAX_JOB_EVENTS` (50 000) event output của Ansible, sau đó một event `ansipatch_truncated`
  ("log truncated…") — marker, trạng thái host và các dòng `ansipatch_*` vẫn được xử lý/lưu; dump gói
  đọc ≤ `MAX_DUMP_BYTES` (32 MB, cắt ở cuối dòng, cảnh báo "inventory incomplete").
- Định tuyến: `kind == "checkpoint"` → `_checkpoint` (mọi job kind); job `etc-diff`/`etc-restore` →
  `_etc`; còn lại → `_apply`.
- Dữ liệu từ host là **không tin cậy**: mọi trường đều qua bộ chuẩn hoá có giới hạn dưới đây.
- Danh sách gói đã cài **không** đi qua marker: file dump `<packages_dir>/<host>.tsv` được fetch và
  nạp riêng (`JobContext._packages`, `packages.parse_package_dump`).

### 6.2 Các kind helper phát ra

| Marker `kind` | Lệnh helper | Playbook | Trường helper gửi | Chuẩn hoá phía server |
|---|---|---|---|---|
| `scan` | `scan` | `scan.yml` | `kind`, `pkg_mgr`, `os`, `kernel`, `updates`, `removals`, `reboot_required`, `warnings`, `fs_removed` (chỉ khi bước prune có kết quả) | `runner.normalize_result` → `_apply` |
| `patch` | `report --kind patch` | `patch.yml` | như scan (không `fs_removed`) + `changed`, `dry_run`, `rebooted`, `failed` | `normalize_result` |
| `rollback` (packages) | `report --kind rollback` | `rollback.yml` | như patch + `snapshots_used` `{tên: snapshot}` (khi state có `actions` có snapshot — apt) | `normalize_result` |
| `rollback` (fs) | `fs-report` | `rollback-fs.yml` | như patch + `method: "fs"`, `fs_merged` | `normalize_result` |
| `reboot` | `status` | `reboot.yml` | `kind`, `pkg_mgr`, `os`, `kernel`, `reboot_required`, `rebooted`, `warnings`; host bị bỏ qua (không force): + `skipped: true`, `reason` = `"no reboot required"` (kiểm xong, không cần) hoặc `"cannot tell if a reboot is needed"` (không kiểm được — dnf thiếu plugin `needs-restarting`; `reboot_required` vẫn `false`, `warnings` nói lý do) | `normalize_result` → `apply_host_facts` (không đụng pending updates; cờ `reboot_required` lấy từ host, kể cả host skipped) |
| `checkpoint` | `checkpoint` | `patch.yml` | `kind`, `pkg_mgr`, `os`, `codename`, `arch`, `ts_snapshot`, `manifest` [`name=version`], `install_times` {tên: epoch}, `auto` [tên], `kernels`, `running_kernel`, `warnings`, `etc_archive_bytes`? (**bỏ qua**: server tự `stat` file), `fs_snapshot`? (từ `ANSIPATCH_FS_SNAPSHOT`; khoá `lv_size`/`vg_free` của probe **bỏ qua**) | `checkpoints.normalize_checkpoint` (+ `normalize_fs_snapshot`) |
| `etc-diff` | `etc-report` | `etc.yml` (diff) | `kind`, `archive_bytes`, `os`, `kernel`, `warnings: []` | không chuẩn hoá: chỉ là tín hiệu "archive sống đã fetch"; server so `etcdiff.compare_archives` |
| `etc-restore` | `etc-restore` | `etc.yml` (restore) | `kind`, `restored` [đường dẫn], `failed` {đường dẫn: lý do} (2.7: rỗng khi xong hết; khác rỗng = dừng giữa chừng, helper thoát rc=2), `backup`, `os`, `kernel`, `warnings` | `runner.normalize_etc_restore` |

Hình dạng phần tử: `updates[]` = `{"name", "current_version", "new_version", "repo", "is_security"}`;
`changed[]` = `{"name", "from", "to"}`.

### 6.3 `normalize_result` (scan, patch, rollback, reboot)

| Trường ra | Quy tắc |
|---|---|
| `kind` | chuỗi ≤ 20 |
| `os`, `kernel` | ≤ 200 |
| `pkg_mgr` | ≤ 20 |
| `reboot_required`, `rebooted`, `dry_run`, `failed`, `fs_merged` | `bool(...)` |
| `updates` | phần tử là object có `name`; `name` ≤ 200, `current_version`/`new_version`/`repo` ≤ 300, `is_security` bool. ≤ `MAX_RESULT_ITEMS` (20 000) phần tử đầu (2.7, F-35); không phải list → `[]` |
| `changed` | phần tử có `name`; `name` ≤ 200, `from`/`to` ≤ 300. ≤ 20 000 phần tử đầu |
| `removals` | ≤ 500 phần tử, mỗi cái ≤ 200 |
| `warnings` | ≤ 50, mỗi cái ≤ 1000, bỏ rỗng |
| `snapshots_used` | ≤ 5000 cặp; tên khớp `PKG_NAME_RE`, giá trị khớp `^\d{8}T\d{6}Z$` |
| `method` | `"fs"` hoặc `null` |
| `fs_removed` | số nguyên > 0, ≤ 100 phần tử |
| `skipped` | `bool(...)` — reboot: host bị bỏ qua (không cần, hoặc không kiểm được) nên không bị reboot |
| `reason` | ≤ 200 hoặc `null` — lý do bỏ qua: `"no reboot required"` hoặc `"cannot tell if a reboot is needed"` |

Tác dụng (`JobContext._apply`): ghi `hosts`/`pending_updates` (`apply_host_result`, hoặc
`apply_host_facts` cho reboot); trạng thái host `changed`/`ok` (giữ `failed` nếu host đã fail hoặc
`failed = true`); `job_hosts.changed_pkgs` và `result` (2.7: + `snapshots_used` cho rollback,
`fs_removed` cho scan, `fs_verified` cho rollback `fs`, `skipped`/`reason` cho reboot; host fail trong dry
run → `changed_pkgs = []`); reboot: host `changed` khi `rebooted`, `ok` khi skipped (không có trạng thái
host riêng — host skipped không làm job `partial`);
rollback apt thành công → hint `verified`; rollback fs merged → đánh dấu `used` trên checkpoint nguồn;
scan có `fs_removed` → đánh dấu `removed`; một dòng log `ansipatch_result` (rollback `fs`: `"snapshot
vg0/ansipatch-N verified – would merge and reboot (dry run)"` / `"merged and rebooted"` thay cho số gói).

Helper `report --failed yes` (2.7) luôn báo `changed` = so sánh thật trước/sau, kể cả khi dry run (trước
đó dry run thất bại báo cả kế hoạch là "would be rolled back").

### 6.4 `normalize_checkpoint` / `normalize_fs_snapshot`

| Trường | Quy tắc |
|---|---|
| `ts_snapshot` | bắt buộc khớp `^\d{8}T\d{6}Z$`, nếu không → **cả checkpoint bị bỏ** (log "checkpoint report is invalid - not stored (rollback impossible)") |
| `manifest` | xét tối đa 50 000 dòng; mỗi dòng `name=version` với `PKG_NAME_RE` / `PKG_VERSION_RE`; lưu sắp xếp; `pkg_count` = số tên |
| `install_times` | chỉ tên có trong manifest, giá trị int > 0 (không phải bool) |
| `auto` | chuỗi khớp `PKG_NAME_RE`, sắp xếp, khử trùng → `auto_pkgs` |
| `kernels` | ≤ 64, mỗi cái ≤ 200 |
| `pkg_mgr` ≤ 20, `os` ≤ 200, `codename` ≤ 50, `arch` ≤ 30, `running_kernel` ≤ 200 | |
| `warnings` | ≤ 50 × 1000 — không lưu ở cột riêng; từ 2.7 (F-33) mỗi cảnh báo thành một dòng log `"[host] checkpoint warning: …"` |
| `etc_archive_bytes` | bỏ qua; server `stat` file `checkpoints/<job>/<host>/etc.tar.gz` (dry run: không archive) |
| `fs_snapshot` | `normalize_fs_snapshot(raw, job_id)`: `type` ∈ `lvm-thin`/`lvm-thick`/`btrfs`/`none` (khác → null); `name` phải khớp `^(ansipatch\|snap)-(\d{1,12})$` **và** mang id job hiện tại; `vg`/`lv`/`pool` `^[A-Za-z0-9+_.-]{1,127}$`; `subvol` không có `.`/`..`; `device` `^/dev/…`; `size_bytes` int ≥ 0; `boot_kernels` ≤ 64; `split_mounts`/`other_mounts` ≤ 50 (đường dẫn tuyệt đối không ký tự điều khiển); `replaced` ≤ 20 tên hợp lệ; `reason` ≤ 1000; `warnings` ≤ 20 × 1000 (2.7, F-33; không có `reason` và không có snapshot → `reason` = cảnh báo đầu); `name` bị xoá nếu `type = none` hoặc thiếu `vg`+`lv` (LVM) / `subvol`+`device` (btrfs) |

Tác dụng (`JobContext._checkpoint`): `save_checkpoint`, log `ansipatch_checkpoint`, hint `install-time`.

### 6.5 `normalize_etc_restore`

`{"kind": "etc-restore", "restored": [chuỗi ≤ 4096, ≤ 2000 phần tử], "failed": {đường dẫn: lý do ≤ 1000},
"backup": ≤ 4096 | null, "warnings": ≤ 50 × 1000}`; `os`/`kernel` bỏ qua. Host `changed` nếu `restored`
khác rỗng, ngược lại `ok` (giữ `failed` nếu đã fail hoặc `failed` khác rỗng). Mỗi file trong `failed` có
dòng log `"[host] NOT restored: <file>: <lý do> (the files after it were not written either)"`.

Helper (2.7, F-26): kiểm **mọi** đích trước khi ghi byte nào (dưới `<root>/etc`, thư mục cha là thư mục
thật, đích không tồn tại / file thường / symlink — symlink bị thay chứ không đi theo; thư mục, thiết bị,
fifo → từ chối cả job, không ghi gì kể cả backup); mỗi file `fsync` trước `os.replace`, thư mục `fsync`
sau; lỗi giữa chừng → dừng, marker liệt kê `restored`/`failed`, rc=2.

### 6.6 etc-diff phía server

Khi nhận marker `etc-diff`, `JobContext._etc` đọc `<data>/jobs/<job>/<host>/etc-live.tar.gz` (do
`etc.yml` fetch) và archive của checkpoint bằng `tarfile` từng member, **không giải nén**: archive nén
≤ 64 MB; từ 2.7 (F-19) archive được đọc như **stream** qua bộ đếm byte đã giải nén (`_CountingReader`):
mọi byte tarfile đọc — header, bản ghi PAX/GNU, thư mục, member bị từ chối — tính vào trần 512 MB; mọi
header tính vào trần 20 000 (`truncated`); tên > 4096 ký tự bị từ chối. Tên member phải là `etc/...`
an toàn (dấu `\` được nhận: unit systemd escape); `rejected` = `["<tên> (<lý do>)"]`, không trùng
(lý do: `outside etc/`, `absolute path`, `'..' in the path`, `name longer than 4096 characters`,
`not a file under etc/`, `duplicate member`…). Kết quả vào `job_hosts.result` (DATABASE.md §3.5.2),
archive sống bị xoá. Lỗi archive → host `failed` `"/etc compare: …"`.

---

## 7. Ansible: extra vars, inventory, môi trường

### 7.1 Gọi ansible-runner (`runner.JobRunner._execute`)

| Tham số | Giá trị |
|---|---|
| `private_data_dir` | `<data>/jobs/<job_id>` (chmod 0700) |
| `project_dir` | `<repo>/ansible` |
| `playbook` | `PLAYBOOKS[kind]`: `scan.yml`, `patch.yml`, `rollback.yml`, `reboot.yml`, `etc.yml` (cả `etc-diff` và `etc-restore`); rollback `method = fs` → `rollback-fs.yml` |
| `inventory` | `<data>/jobs/<job_id>/inventory/hosts.json` |
| `extravars` | `build_extravars(...)` §7.2 |
| `envvars` | `_envvars()` §7.4 |
| `forks` | scan: số host; khác: `params.serial` (mặc định 1); kẹp trong 1–25 |
| `timeout` | `job_timeout_min × 60` giây |
| `ident` | `"run"`; `quiet=True`; `event_handler` trả `False` (không ghi file JSON từng sự kiện) |
| `cancel_callback` | `True` khi user cancel hoặc service đang dừng (ansible-runner hỏi ~5 s/lần) |

Dọn dẹp sau cancel/timeout/kill: `cleanup.yml`, `private_data_dir = <data>/jobs/<id>/cleanup`,
`extravars = {"ansipatch_job_id": <id>}`, forks = số host (≤ 25), timeout 120 s, `cancel_callback` =
service đang dừng (2.7, F-24) (`runner.JobRunner._cleanup`). Host dọn không được giữ
`cleanup_pending = 1`, lần khởi động sau thử lại **chỉ** các host đó, tối đa 3 lần (2.7, F-25).

Tắt service (2.7, F-24): `JobRunner.stop()` chờ job đang chạy + lượt dọn **tổng cộng** ≤ 40 s
(`STOP_TIMEOUT_S`, dưới `TimeoutStopSec=60` của unit) rồi lifespan đóng DB; thread nào còn ghi sau đó
nhận `DBClosed` → một dòng log warning, không traceback.

### 7.2 Extra vars theo kind (`runner.build_extravars`)

Chung cho mọi job: `ansipatch_job_id` (int), `apt_lock_timeout` (setting). Thêm `packages_dir` (đường
dẫn tuyệt đối `<data>/jobs/<id>/packages`) cho `scan`, `patch`, `rollback` (cả fs).

| kind | Extra vars thêm |
|---|---|
| `scan` | `fs_snapshot_keep`: `{tên host: [job id]}` — snapshot fs server còn giữ (`db.fs_snapshot_keep`, luôn gửi); `fs_snapshot_remove`: int — chỉ job "Remove snapshot" |
| `patch` | `patch_mode` (`params.mode`), `packages` [str], `reboot_policy` (`params.reboot`), `autoremove`, `dry_run`, `patch_serial`, `reboot_timeout`, `fs_snapshot` (`"auto"`\|`"off"` từ setting), `fs_snapshot_max_gb`, `checkpoint_dir` (tuyệt đối `<data>/checkpoints/<job>`, chmod 0700; playbook fetch vào đó `<host>/etc.tar.gz` và `<host>/checkpoint.json` — bản sao marker checkpoint, lấy **trước** mọi thay đổi gói; server lưu lại từ bản này khi lưu marker lỗi, rồi xoá) |
| `rollback` (packages) | `rollback_plan`: `{tên host: [{"name", "version", "from", "snapshot", "auto"}]}` (chỉ item downgrade/reinstall; `from` = bản patch đã cài, `null` = patch đã gỡ gói — 2.7), `reboot_policy`, `restart_services`, `dry_run`, `patch_serial`, `reboot_timeout`, `snapshot_probe_max`, `allow_drift` (bool, 2.7) |
| `rollback` (fs) | `fs_rollback`: `{tên host: {"type", "vg", "lv", "name", "subvol", "device", "boot_separate", "kernel"}}` (`rollback.fs_plan`), `dry_run`, `patch_serial`, `reboot_timeout`, `fs_source_job_id` |
| `reboot` | `patch_serial`, `reboot_timeout`, `force_reboot` (bool, `params.force`; thiếu = `false`) |
| `etc-diff` | `etc_mode: "diff"`, `etc_fetch_dir`: `<data>/jobs/<id>` (tuyệt đối) |
| `etc-restore` | `etc_mode: "restore"`, `etc_restore_archive`: `<data>/jobs/<id>/restore.tar.gz` (runner dựng từ đúng các file đã chọn) |

Trên host, mọi playbook dùng `ansipatch_dir = /var/lib/ansipatch/jobs/<job>` (từ 2.7, F-01; helper +
state, xoá trong `always`); rollback apt dùng thêm `/var/lib/ansipatch/jobs/<job>-apt`; etc-restore lưu
bản cũ ở `/var/backups/ansipatch/etc-restore-<job>.tar.gz`.

Kiểm "drift" (2.7, F-22): helper `rollback-plan` so bản đang cài của từng gói với `from` (bản patch đã
cài) và `version` (đích). Khác cả hai (vd người khác đã nâng tiếp sau patch, hoặc cài lại gói patch đã
gỡ) → **cả host fail** `"drifted since the patch (run a new preview, or roll back with allow_drift):
curl: 1.2 installed, expected 1.1; …"`, trừ khi `--allow-drift yes` (extra var `allow_drift`). Item không
có `from` (kế hoạch tạo trước 2.7) không bị kiểm.

### 7.3 Inventory (`runner.build_inventory`)

```json
{"all": {
  "hosts": {
    "<tên host>": {"ansible_host": "<address>", "ansible_user": "<ssh_user>", "ansible_port": 22,
                   "ansible_become": true}
  },
  "vars": {"ansible_python_interpreter": "auto_silent",
           "ansible_ssh_private_key_file": "<ssh_key_path, đã expanduser>",
           "ansible_ssh_common_args": "<ssh_common_args>"}
}}
```

`ansible_become = (ssh_user != "root")` (sudo). Hai biến SSH chỉ có khi setting khác rỗng. Host lấy
theo `host_id` lúc job bắt đầu (`db.job_inventory_hosts`): host bị xoá trong lúc chờ bị bỏ, host bị
đổi tên dùng tên mới.

### 7.4 Biến môi trường (`runner.JobRunner._envvars`)

ansible-runner khởi tạo môi trường từ môi trường của process AnsiPatch (`os.environ`, kể cả proxy)
rồi ghi đè bằng:

| Biến | Giá trị | Vì sao |
|---|---|---|
| `PATH` | thư mục chứa interpreter (venv `bin`) + `PATH` hiện tại | tìm `ansible-playbook` trong venv |
| `ANSIBLE_NOCOLOR` / `ANSIBLE_FORCE_COLOR` | `1` / `0` | log sạch |
| `ANSIBLE_HOST_KEY_CHECKING` | `True` | ansible-runner mặc định tắt; AnsiPatch giữ bật, lần đầu nhờ `StrictHostKeyChecking=accept-new` |
| `ANSIBLE_PIPELINING` | `True` | nhanh hơn |
| `ANSIBLE_TIMEOUT` | `20` | timeout kết nối SSH (giây) |
| `ANSIBLE_DEPRECATION_WARNINGS`, `ANSIBLE_LOCALHOST_WARNING` | `False` | bớt nhiễu |

Biến môi trường playbook truyền cho helper trên host (JSON): `ANSIPATCH_WARNINGS`,
`ANSIPATCH_EXTRA_WARNINGS`, `ANSIPATCH_PACKAGES` (mode packages), `ANSIPATCH_FS_SNAPSHOT` (kết quả
`fs-snapshot create|probe` → marker checkpoint), `ANSIPATCH_FS_PRUNE` (kết quả prune → `fs_removed`
của marker scan), `ANSIPATCH_APT_OPTS` (tuỳ chọn apt của universe snapshot khi rollback).

---

## 8. Điểm lệch / bất thường phát hiện khi viết tài liệu

Các mục ~~gạch~~ đã sửa ở 2.7 (đợt review 29/11, đợt 2a — WORKLOG §45).

1. ~~WebSocket đóng 4401/4404 trước `accept()`~~ — 2.7 (F-34): accept rồi đóng, trình duyệt thấy mã.
2. ~~`POST`/`PUT /api/hosts` trả host không có cờ tính toán~~ — 2.7 (F-35): `annotate()` như GET.
3. ~~`fs-snapshot/remove` 201 nhưng `schedules/{id}/run` 200~~ — 2.7 (F-35): cả hai 201.
4. Schema OpenAPI tự sinh chỉ khai báo 200/201/422; 400/401/403/404/409/429 không có trong `/openapi.json`.
5. `GET /api/jobs/{id}/rollback-preview` (GET) ghi `snapshot_hints` nguồn `launchpad` — có tác dụng phụ.
6. ~~`normalize_result` không giới hạn số phần tử `updates`/`changed`~~ — 2.7 (F-35): ≤ 20 000.
7. ~~Cảnh báo của marker checkpoint bị bỏ (snapshot lỗi hiện "off or dry run")~~ — 2.7 (F-33).
8. ~~`GET /api/jobs` nhận `kind`/`status` tuỳ ý~~ — 2.7 (F-35): 422.
9. ~~`POST /api/password` không bị hãm khi sai `current_password`~~ — 2.7 (F-35).
10. ~~Replay WebSocket cắt ở 20 000 dòng~~ — 2.7 (F-27): replay theo trang tới hết, `GET /api/jobs/{id}/log`.
    `GET /events` vẫn trả ≤ 20 000 dòng mỗi lần (phân trang bằng `after_id`).
11. Đã rà lại toàn bộ thay đổi của đợt 1 (409 sửa/xoá host, body `fs-snapshot/remove`, `waiting_for`,
    `/var/lib/ansipatch`, `checkpoint.json`, rescan `auto:rescan`, cleanup theo host, `initial-password.txt`,
    `is_server`).
