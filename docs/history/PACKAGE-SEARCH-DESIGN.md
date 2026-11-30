> **Lịch sử:** thiết kế 17/11/2026, đã làm ở 2.2.0 (scope `security` 2.3.1, lịch sử gói 2.6.0) — hành vi hiện tại: [FEATURES.md](../FEATURES.md) (Packages), [API.md](../API.md) §2.4.

# Thiết kế: Package search + liên kết host bị ảnh hưởng (v3 đề xuất)

**Ngày:** 2026-11-17 · **Trạng thái:** thiết kế, chờ duyệt để code.

## 1. Bài toán

Hiện tại dữ liệu đi theo chiều **host → packages** (mở host mới thấy gói). Chiều ngược lại chưa có: *"openssl đang nằm trên những host nào, version nào, host nào đang có bản vá chờ?"* — đây là câu hỏi đầu tiên khi có CVE mới. Các tool thương mại đều có view này ("Finding servers that have package X" của Micro Focus SA, "Packages in use" của Puppet, package list của PatchMon).

## 2. Nguồn dữ liệu — điểm mấu chốt của thiết kế

Hai mức trả lời, khác hẳn nhau về chi phí:

| Mức | Trả lời được | Dữ liệu cần | Hiện có chưa |
|---|---|---|---|
| **A. Pending updates** | "Host nào đang CHỜ bản vá của gói X" | bảng `pending_updates` | **Có sẵn** — chỉ cần API + UI, không đụng playbook |
| **B. Installed packages** | "Host nào đang CÀI gói X version Y" (đúng câu hỏi CVE) | inventory gói đã cài per host — **chưa thu thập** (checkpoint có manifest nhưng chỉ của host đã patch, tại thời điểm patch) | Phải thêm bước thu thập trong scan |

→ Làm **cả hai trong một trang**, vì chỉ có A thì không trả lời được câu CVE ("host chưa có update pending vẫn có thể đang cài version dính lỗi").

### Thu thập installed packages (mức B)
- `scan.yml` (và bước quét cuối của patch/rollback): helper dump `dpkg-query -W` / `rpm -qa` ra file trên host → `ansible fetch` về server → server parse và thay trọn bảng mới `installed_packages` của host đó.
- **Không** nhét vào marker JSON: ~2.000 gói ≈ 80–100KB sẽ phình bảng `job_events` (marker được lưu nguyên dòng vào log). Dùng đường fetch như archive /etc đã có sẵn pattern.
- Dung lượng: 2.000 gói/host; lab 7 host ≈ 14k dòng; 200 host ≈ 400k dòng ≈ ~25MB SQLite — vẫn nhẹ, cần index `(name)` và `(host_id)`.

## 3. Schema

```sql
CREATE TABLE installed_packages (
    id         INTEGER PRIMARY KEY,
    host_id    INTEGER NOT NULL REFERENCES hosts(id) ON DELETE CASCADE,
    name       TEXT NOT NULL,
    version    TEXT NOT NULL,
    arch       TEXT,
    UNIQUE (host_id, name, arch)
);
CREATE INDEX ix_installed_name ON installed_packages(name);
-- hosts thêm cột last_pkg_sync_at (lần cuối inventory gói được cập nhật)
```
Thay trọn per host trong 1 transaction sau mỗi scan (giống `pending_updates`). Migration schema v3→v4.

## 4. API

```
GET /api/packages?q=openssl&scope=all|installed|pending&limit=50&offset=0
  → [{name, installed_hosts: 7, versions: ["3.0.13-0ubuntu3.4", "...+1"],
      pending_hosts: 3, security_hosts: 2, max_new_version}]
GET /api/packages/{name}
  → {name, hosts: [{host_id, host_name, groups, installed_version,
      pending_new_version, is_security, repo, last_sync}], summary}
```
- `q` tối thiểu 2 ký tự, match substring không phân biệt hoa thường (`LIKE %q%`), hỗ trợ cả tên dạng `libssl*` (dịch glob → LIKE).
- Aggregate bằng SQL GROUP BY — không kéo hết về Python.

## 5. UI — trang "Packages" mới (menu chính)

1. **Ô search** to ở đầu trang (autofocus). Kết quả là bảng gộp theo tên gói:
   `tên gói | cài trên N host | version phân bố | pending trên M host [badge security] |`
2. Click một gói → **trang chi tiết gói**: bảng từng host bị ảnh hưởng — host, group, version đang cài, version sẽ lên, badge security, lần sync cuối. Có checkbox chọn host.
3. **Hành động ngay từ trang gói** (điểm "link tới host bị ảnh hưởng" thành hành động, không chỉ xem):
   - **"Patch gói này trên các host đã chọn"** → mở modal New job prefill: kind=patch, mode=`packages`, packages=[tên gói], hosts=các host tick — dùng luôn luồng job sẵn có.
   - **"Scan lại các host đã chọn"** — khi nghi dữ liệu cũ.
4. Trang host detail thêm tab **"Installed"** (search trong host, lazy load) bên cạnh tab pending updates hiện tại.
5. Dashboard không đổi (tránh phình).

## 6. Độ tươi của dữ liệu & edge case

- Inventory installed chỉ đúng tại **lần scan cuối** → mọi bảng đều hiện `last sync` và host stale bị badge vàng như hiện tại. Patch/rollback/reboot xong đều refresh inventory (các playbook này đã re-scan sẵn, chỉ thêm dump+fetch).
- Host chưa từng scan từ khi có v3 → không có dòng installed; trang Packages đếm host đó vào "chưa có dữ liệu" thay vì coi là "không cài".
- Multi-arch (`libssl3t64:amd64` + `:i386`): giữ cột `arch` riêng, search theo base name vẫn gom cả hai.
- dnf: `rpm -qa --qf '%{NAME} %{VERSION}-%{RELEASE} %{ARCH}\n'` — cùng format parse.

## 7. Ngoài phạm vi (ghi để không trôi scope)

- **CVE/USN mapping** (gói X dính CVE-2026-xxxx không): cần nguồn OVAL/USN của Ubuntu, là một feature lớn riêng — để v4 nếu cần.
- Lịch sử version theo thời gian (ai nâng gì khi nào) — đã trả lời được một phần qua job history.

## 8. Ước lượng thay đổi

| Phần | Mức |
|---|---|
| DB + migration + API | vừa — 1 bảng, 2 endpoint, SQL aggregate |
| Playbook/helper | nhỏ — thêm lệnh dump + 1 task fetch vào 3 playbook |
| UI | vừa — 1 trang mới + 1 tab host + prefill modal job |
| Test | parse dump, replace-per-host, API search/aggregate, glob→LIKE |
