# AnsiPatch — Quy ước giao diện

> Áp dụng cho `static/style.css`, `static/app.js`, `static/index.html` ở **bản hiện tại**. Người dùng thấy gì
> trên từng trang: [FEATURES.md](FEATURES.md). Ràng buộc bảo mật của frontend (CSP): [SECURITY.md](SECURITY.md)
> §2.1. Cách sửa và kiểm một màn hình: [DEVELOPER-GUIDE.md](DEVELOPER-GUIDE.md) §4.6.

## 1. Ý tưởng chủ đạo: "khung im lặng, trạng thái lên tiếng"

AnsiPatch là bàn điều khiển của người trực vá lỗi: việc chính là **nhìn ra host nào đang có rủi ro** rồi ra
lệnh. Vì vậy:

- **Khung giao diện chỉ có mực và giấy** (dark: mực xanh than `#0e1319`; light: giấy lạnh `#f1f3f6`). Nút
  chính **không** xanh dương như mọi admin template mà là nút *đảo màu* (chữ tối trên nền sáng ở dark theme) —
  trung tính, không giành màu với trạng thái.
- **Màu bão hoà chỉ dành cho trạng thái/rủi ro**, cố định trên mọi trang:

| Màu | Nghĩa | Ví dụ |
|---|---|---|
| Đỏ | bảo mật, thất bại, nguy hiểm | tile *Security updates*, badge `security`, thanh security trong chart, `failed`, `unreachable`, gói `excluded` khi rollback, nút Delete / rollback thật / patch thật, badge "this server", "cleanup failed" |
| Hổ phách | cần reboot, partial, cảnh báo | *Reboot required*, `partial`, `canceling`, callout cảnh báo, "cleanup pending", dòng `changed` trong console |
| Vàng | dữ liệu cũ | `stale`, `no data` |
| Xanh lá | khoẻ, thành công | `success`, `up to date`, SSH OK, switch bật, nguồn snapshot `verified` |
| Xanh dương | đang chạy / thông tin | `running` (chấm nhấp nháy), `downgrade`, nguồn `launchpad`, dòng `ansipatch` trong console |
| Tím / xanh ngọc / cam / xanh dương | loại job | chỉ ở tag loại job: patch tím, scan và compare `/etc` xanh ngọc, rollback và restore `/etc` cam, reboot xanh dương (`KIND_COLORS`) |

- **Điểm nhấn duy nhất — bảng đèn báo (annunciator):** hàng tile trên Dashboard / trang host / trang gói là
  *một dải liền* các "đèn", không phải các card rời. Đèn **tắt** (vòng rỗng, số màu chữ thường) khi bình
  thường; **sáng** (chấm đặc + quầng, số đổi màu, nền ửng màu) chỉ khi cần người xử lý (`alert` = true). Đèn
  **không có dữ liệu** (`.tile.unknown`, host chưa scan): chấm viền đứt, số "–" màu `--text-3`.
- **Console luôn là terminal tối** ở cả hai theme: monospace, mỗi dòng có "ray" màu bên trái theo loại sự kiện.

Những thứ đã bỏ có chủ ý (đừng thêm lại): accent xanh dương cho nút chính (trùng màu "running"), tile dạng
card rời có sọc màu luôn hiện, nhãn IN HOA giãn chữ, logo gradient, console đổi màu theo theme.

## 2. Token

Tất cả ở `:root` trong `style.css`. Theme sáng định nghĩa lại **cùng tên token** ở hai chỗ:
`[data-theme="light"]` và `@media (prefers-color-scheme: light) [data-theme="system"]` — sửa token phải sửa
cả hai. Không thêm token màu mới khi một token có sẵn đúng nghĩa.

### 2.1 Màu

| Token | Dark (mặc định) | Light | Dùng cho |
|---|---|---|---|
| `--bg` | `#0e1319` | `#f1f3f6` | nền trang |
| `--rail` | `#0a0f14` | `#e7ebf0` | sidebar |
| `--panel` | `#141a22` | `#ffffff` | panel, modal, dải đèn |
| `--raised` | `#19212b` | `#f6f8fa` | header bảng, nút thường, callout, chân modal, hàng chọn nhiều |
| `--sunken` | `#0b1015` | `#ffffff` | ô nhập |
| `--hover` | `#1d2631` | `#edf1f5` | hover dòng/nút |
| `--line` / `--line-2` | `#232c37` / `#34404e` | `#dbe1e8` / `#c2cbd6` | viền nhẹ / viền control |
| `--text` / `--text-2` / `--text-3` | `#e2e8ef` / `#9ba7b6` / `#8592a3` | `#121a24` / `#4c5868` / `#636e7f` | chữ chính / phụ / mờ. `--text-3` đạt ≥ 4.5:1 trên `--bg`, `--panel`, `--raised`, `--hover` ở cả hai theme |
| `--inverse` / `--on-inverse` | `#e6edf5` / `#0e1319` | `#121a24` / `#ffffff` | nút chính, segmented đang chọn, logo |
| `--link` / `--focus` | `#9cc3ff` / `#8ab4ff` | `#1d5bc9` / `#1d5bc9` | link / vòng focus |
| `--red` `--amber` `--yellow` `--green` `--blue` `--violet` `--cyan` `--gray` | `#ff6b6b` `#f2a93b` `#e3c94d` `#3fcf8e` `#5aa2ff` `#b18cff` `#45c6d6` `#8792a2` | `#d2352f` `#c27400` `#a88600` `#138a55` `#2163d1` `#7748d6` `#0d8291` `#6a7585` | tín hiệu |
| `--*-ink` | bản sáng hơn của từng màu | bản tối hơn | chữ đặt trên nền ửng màu (badge, nút danger) |

Badge/nút màu dùng `color-mix(in srgb, var(--c) var(--tint), transparent)` cho nền và `var(--edge)` cho viền
(dark 15% / 38%, light 11% / 34%); mỗi màu chỉ khai báo `--c` / `--ci` qua class `.red`, `.orange`, `.yellow`,
`.green`, `.blue`, `.purple`, `.cyan`.

Console (cố định, mọi theme): `--con-bg #0a0e13`, `--con-text #c8d3de`, `--con-task #eef3f8`, `--con-ok
#6fdca4`, `--con-changed #f2c15c`, `--con-failed #ff8178`, `--con-info #8cbcff` (dòng ansipatch),
`--con-stats #c7a7ff`, `--con-skip #7f8a9a`, `--con-dim #717d8e` ("Waiting for output…") — mọi cặp ≥ 4.5:1
trên nền console.

### 2.2 Chữ (chỉ font hệ thống, không tải webfont)

- Sans: `"Inter", "Segoe UI Variable Text", "Segoe UI", system-ui, …`.
- Mono: `"JetBrains Mono", "Cascadia Mono", ui-monospace, …` — **chỉ** cho dữ liệu là mã: tên gói, version,
  kernel, địa chỉ SSH, cron, snapshot ID, đường dẫn, console. Không dùng mono cho nhãn trang trí.

| Bậc | Cỡ | Dùng cho |
|---|---|---|
| `--fs-xs` | 11.5 px | badge, nhãn trục biểu đồ, chip arch (10.5 px) |
| `--fs-sm` | 12.5 px | nhãn tile, header bảng, dòng phụ, hint |
| `--fs-td` | 13.5 px | ô bảng |
| `--fs-base` | 14 px / 1.5 | thân, control |
| `--fs-md` | 15 px | tiêu đề panel (`h2`), tiêu đề mục Settings (`.section-title`) |
| `--fs-lg` | 17 px | tiêu đề modal |
| `--fs-xl` | 22 px / 1.2, đậm 650 | tiêu đề trang (`h1`) |
| `--fs-num` | 30 px, `tabular-nums` | số trên đèn |

Số trong bảng luôn `font-variant-numeric: tabular-nums`. Tiêu đề `text-wrap: balance`. Sentence case cho nút
và tiêu đề. Ngày giờ hiển thị cố định `YYYY-MM-DD HH:MM` theo giờ trình duyệt (sắp xếp được, giống log).

### 2.3 Khoảng cách, hình khối, mật độ

- Lưới 4 px: `--s1`…`--s7` = 4, 8, 12, 16, 24, 32, 48. Lề trang 24/32 px (desktop), 20 px (≤ 1100), 12–16 px
  (≤ 700). Khoảng giữa panel 16 px.
- Bo góc theo cấp: panel 10 px (`--r-panel`), modal 12 px, control 7 px (`--r-ctl`), tag 4 px (`--r-tag`),
  pill trạng thái tròn hẳn.
- Mật độ "vận hành": dòng bảng ~40 px, nút 32 px (nhỏ 26 px), toolbar 52 px. Không bóng đổ dưới panel; bóng chỉ
  cho lớp nổi (modal, toast, menu theme).

## 3. Thành phần

### 3.1 Khung và điều hướng

| Thành phần | Quy ước |
|---|---|
| **Sidebar** | 232 px (`--sidebar-w`); mục đang mở: nền panel + vạch dọc 3 px + `aria-current="page"`. Chân: user + *Sign out*, nút theme, số phiên bản (từ `<meta name="ansipatch-version">`) |
| **Menu theme** (`.theme-wrap`, `.theme-menu`, `.theme-item`) | Nút "Theme: Dark" mở menu Dark / Light / System (`aria-pressed`), Esc/focusout đóng; lưu `localStorage["ansipatch-theme"]`, mặc định Dark. Sidebar `z-index: 6` để menu nổi trên toolbar dính (z 4); ≤ 700 px menu mở xuống |
| **Router** | hash (`#/jobs/5`); bộ lọc + trang nằm trong query (`#/jobs?status=…`, `#/hosts?filter=…`, `#/packages?q=&scope=`, `?tab=`), ghi bằng `history.replaceState` (không tạo mục history mỗi lần gõ). `ctx.guard` = route hỏi trước khi rời trang (Settings chưa lưu) |
| **Toolbar dính** | `.toolbar` trong `.sticky-list`; `html { scroll-padding-top: 72px }` để phần tử được focus bằng phím không nằm dưới toolbar |

### 3.2 Hiển thị dữ liệu

| Thành phần | Quy ước |
|---|---|
| **Đèn (tile)** | `.tiles` là flex, mỗi `.tile` `flex: 1 1 196px` — hàng cuối giãn ra, không ô trống; ≤ 700 px lưới 2 cột, tile lẻ cuối chiếm cả hàng. `.tile.alert` = đèn sáng; `.tile.unknown` = không có dữ liệu. Tile có link: cả ô là `<a>`. Tile "Pending versions" (`.tile-versions .rel`): ≤ 3 dòng bản chờ theo bản phát hành OS + "+N other releases" |
| **Bảng** | Header sticky dưới toolbar dính, sentence case. ≤ 1100 px bảng cuộn ngang **trong** panel và `th` dính `top: 0` của khung cuộn (không đè dòng đầu). Lỗi trong ô (`td.cell-err`) chỉ hiện dòng đầu, `title` có đủ |
| **Badge trạng thái** | `.badge.status`: pill + chấm màu; `running` chấm nhấp nháy (tắt khi giảm chuyển động) |
| **Tag loại job** | `.badge.kind`: góc vuông 4 px, chỉ viền + chữ màu — phân biệt được với trạng thái cùng màu |
| **Badge sự kiện** | `security` đỏ, `reboot`/`required` hổ phách, `rebooted` xanh dương, `stale`/`no data` vàng, `dry run`/`kernel`/`new`/`skipped` xám (`skipped` = job reboot bỏ qua host không cần reboot, dòng dưới "no reboot required"; host **không kiểm được** → `skipped` hổ phách `.badge.orange` + "cannot tell if a reboot is needed"); chip `force` ở cột Job của schedule reboot; "this server" `.badge.red` (`serverBadge()`); "missing group"; "rolled back by #N" |
| **Tên gói** (`.pkg-name` + `.arch`) | tên gốc + chip arch 10.5 px viền `--line` cho `name.arch` (RPM) và `name:arch`, `translate="no"`; giá trị gửi API giữ tên đầy đủ (`splitPkg`, `pkgName`) |
| **Chip** | `.chip` không gãy chữ (`nowrap`); `.chip .rel` = nhãn bản phát hành OS cạnh version; chip snapshot cạnh gói của rollback (xanh khi khác kế hoạch — dò lùi) |
| **Biểu đồ** | SVG vẽ tay, màu qua class (`.bar.sec`, `.bar.success`…). *Pending updates by host*: thanh ngang chồng security (đỏ) + other (xám), mỗi thanh là link tới host, `<title>` tooltip, `aria-label` tóm tắt. *Job history*: cột chồng theo trạng thái, nhãn "jobs per day". Legend dưới biểu đồ |
| **Console** | `role="log"`, focus được bằng Tab. Dòng TASK đậm, dải nền mờ; failed/changed/ansipatch có ray trái màu. Dòng trống đầu mỗi TASK bị bỏ **khi hiển thị** (log tải về giữ nguyên). Bỏ *Auto-scroll* rồi cuộn lên: có dòng mới → nút **Latest** góc dưới phải. Thông điệp `gap` → tải lại trạng thái job; đóng 4401 → form đăng nhập; 4404 → "job not found" |
| **Trạng thái rỗng / tải / lỗi** | Rỗng: một câu nói việc cần làm ("Never scanned – run a scan.", "No job matches the filters.", "No host matches “zzz”." — `.pick-empty` trong `.pick-list`); đang tải: spinner + "Loading…" (`role="status"`); lỗi: callout đỏ với thông điệp server; lỗi form: `.err-text` (`aria-live`) |
| **Callout** | `.callout` (thông tin), `.callout.warn` (hổ phách), `.callout.err` (đỏ: "this server" — `serverCallout()`, cleanup gave up, kế hoạch rollback đổi) |

### 3.3 Điều khiển và hộp thoại

| Thành phần | Quy ước |
|---|---|
| **Nút** | Thường (raised + viền), **chính** (đảo màu), danger (đỏ ửng — mọi hành động thật nguy hiểm), warn (hổ phách ửng), ghost (`attn` = hổ phách cho reboot cần thiết), `linkish` (*select all*, *clear*, *Sign out*). Nút chỉ có icon tự có `aria-label` = tooltip. Chữ nút có dấu `…` khi mở hộp thoại (`Reboot…`, `Patch…`, `Rollback…`) |
| **Modal** | `role="dialog"`, `aria-modal`, tiêu đề là `aria-labelledby`; `.modal` là flex: tiêu đề + chân luôn thấy, `.modal-body` cuộn (`max-height: calc(100dvh - 12vh)`, 390 px: `- 24px`). Tab/Shift+Tab xoay vòng trong modal; Esc / bấm nền / nút × (`aria-label="Close"`) đóng và trả focus về nút đã mở. `openModal()` trả `titleEl` để đổi tiêu đề theo nội dung. `.modal-foot .foot-check` = checkbox nằm trái chân (dry run của rollback) |
| **Hộp xác nhận** | `confirmDialog(title, message, okLabel, danger, cancelLabel)`: liệt kê đối tượng (host, mode, reboot policy, serial, dry run); nhãn huỷ nói rõ hệ quả ("Keep running", "Keep it queued") |
| **Dialog reboot** (`rebootConfirm()`) | **Một** hàm cho mọi đường vào reboot (dashboard, Hosts dòng + hàng loạt, trang host, xác nhận của New job). Câu theo scan ("According to the last scan, 2 of these 4 hosts need a reboot…" — không nói "selected": tile dashboard tự chọn host), host chia nhóm — mỗi nhóm là `h3.reboot-group-title` + `ul.host-list` (`aria-labelledby`): *Will reboot (reboot required)*, *Skipped unless forced* / *Will reboot (forced)*, *Unknown (never scanned)*; ô *Force reboot* có nhãn (`forceRebootLabel(one)`), Serial (> 1 host), `serverCallout`, callout warn `rebootWarning({one, serverShown, force})` (số ít/nhiều; bỏ câu về server AnsiPatch khi đã có `serverCallout`; + câu Force). Nhóm host do `rebootGroups()` dựng — Run now của schedule reboot dùng lại (chỉ xem). Nút danger đổi theo Force: "Reboot N hosts" / "Reboot if required". New job: Force/Serial chỉ hiển thị (`ul.reboot-options`) |
| **Target cố định** (`.target-fixed`, `.target-chip`) | Dialog job mở từ một host/lựa chọn: "Target: web-01 – change…" thay vì cả bộ chọn; tiêu đề theo loại + target |
| **Bộ chọn host** (`.chips-pick`, `.pick-list`) | Group là chip, host lọc theo tên; host "this server" phải qua confirm riêng khi tick |
| **Hàng chọn nhiều** (`.sel-bar`, `.warn-text`) | Chỉ hiện khi có chọn, full width trong toolbar, nền `--raised`; "3 selected (2 hidden by the filter)" màu hổ phách, `aria-live` |
| **Ô lỗi** | `[aria-invalid="true"]`: viền + quầng đỏ cho input/select/textarea; focus ô lỗi đầu; sửa ô là bỏ dấu. Thông điệp theo field ("SSH port must be a number from 1 to 65535.") — `FIELD_LABELS`, `friendlyError` |
| **Settings** | `.section-title` (tiêu đề mục thật), `.field-label` + `.help-btn` "?" (`aria-expanded`/`aria-controls`) mở `.hint.more`; ô số `input.num` 150 px xếp trong `.field-row.compact`; `.save-state` "Unsaved changes" |
| **Rollback dialog** | Callout cảnh báo đầu; mỗi host một khối `.rb-host` (badge đếm: downgrade xanh, reinstall tím, excluded đỏ, kernel/new xám); `.rb-host.rolled` = đã rollback (mờ, không tick sẵn); bảng gói `.rb-table` cuộn riêng ≤ 320 px; nguồn snapshot là badge nhỏ (`verified` xanh lá, `launchpad` xanh dương, `install time` xám, `repo` cho dnf); `.fs-mode .snap-col` ẩn cột snapshot khi method fs; option fs `disabled` "(no snapshot available)"; cảnh báo cố định trong `details.rb-warn-box` (mở lần đầu, sau đó gập — `localStorage["ansipatch-rb-warnings-seen"]`); `.rb-refused` = host bị từ chối + lý do; dry run cạnh nút chính |
| **Panel snapshot fs** (trang host) | kv: tên, loại (thin: "thin – grows with changes (origin 12 GB)"), job đã chụp, thời điểm; nút *Remove snapshot…* |
| **So sánh `/etc`** | bảng file với bộ lọc Changed/All/Modified/Added/Removed, checkbox tắt có `title` lý do, link *Diff* mở modal `<pre>` (chèn bằng `textContent`) |
| **Schedule** | segmented *Repeat* / *Once at* (`datetime-local`, giờ trình duyệt), *Presets…*, preview cron đỏ (`hint bad`) khi sai hoặc không bao giờ chạy |
| **Toast** | Góc phải dưới, ray trái theo loại; `#toasts` là `aria-live="polite"`, toast lỗi `role="alert"` |

## 4. Chuyển động

Chỉ chuyển động khi đáp lại thao tác: modal hiện (mờ + nhích 8 px, 160 ms), toast trượt lên, nút Latest, hover
đổi màu 120 ms (chỉ `background-color`/`border-color`/`color`, không `transition: all`). Tự chạy duy nhất: chấm
`running` và spinner. `prefers-reduced-motion: reduce` → mọi animation ~0, chấm running đứng yên.

## 5. Focus và bàn phím

- Một kiểu focus: vòng 2 px `--focus`, cách 2 px (`:focus-visible`, click chuột không hiện vòng). Ô nhập: viền
  `--focus` + quầng 3 px.
- **Skip to content** là phần tử Tab đầu tiên (focus vào `<main>`; không đổi hash).
- Esc đóng modal trên cùng; Enter trong ô tên group tạo group (form host lẫn dialog Groups); Enter submit form
  login/password/settings.
- Control không có nhãn hiển thị có `aria-label` (ô tìm kiếm, select lọc, "N / page", checkbox "Select web-01",
  switch schedule). Segmented (loại job, tab, theme) dùng `aria-pressed`.

## 6. Responsive

| Bề rộng | Hành vi |
|---|---|
| > 1100 px | Sidebar đầy đủ; bảng không cuộn ngang riêng |
| ≤ 1100 px | Sidebar thu thành **rail 64 px** chỉ icon (tooltip, nhãn cho screen reader); lưới 2 cột → 1 cột; bảng cuộn ngang trong panel, header dính khung cuộn |
| ≤ 700 px | Sidebar thành **thanh trên** (logo, 6 icon, theme, Sign out); đèn 2 cột; ô tìm kiếm full width; modal sát mép 8 px; console cao 60vh; toast full width |
| 390 px | Phải giữ: không cuộn ngang cấp trang (`scrollWidth` = 390) trên mọi trang và dialog rollback; chân dialog rollback thấy được ở 390 × 844 |

## 7. CSP cho người sửa UI

Không inline `<script>`/`<style>`, không `style: "..."` trong `h()`, không `setAttribute("style")`, không
`innerHTML`. Cần style → class trong `style.css`; giá trị động → CSSOM (`el.style.setProperty("--x", …)`).
`tests/test_security.py::test_frontend_is_csp_clean` fail nếu vi phạm.

## 8. Hook DOM giữ nguyên (script test của reviewer)

`.tiles`, `.tile .label`, `.page-head`, `.toolbar`, `.sticky-list`, `.panel`, `.modal`, `#modal-root`,
`.modal-foot`, `.err-text`, `.toast`, `.console .ln`, `.kv`, `.badge`, `.rb-host`, `.chips-pick`, `.pick-list`,
`select.page-size`, `td.cell-err`, `.sidebar-foot`, `meta[name=ansipatch-version]` — cùng selector, cùng nghĩa
(`test_frontend_keeps_reviewer_hooks`). Ổn định thêm: `.badge.status`, `.badge.kind`, `.console-wrap`,
`.console-jump`, `.theme-btn`, `.skip-link`, `.btn.linkish`, `.btn.icon-only`. Script tìm nút theo chữ phải
dùng ký tự `…` thật.

## 9. Kiểm khi sửa UI

| Nhóm | Phải đạt | Để lại có chủ ý |
|---|---|---|
| Accessibility | nút icon có `aria-label`; control không nhãn có `aria-label`; icon `aria-hidden`; toast/err-text/số đã chọn `aria-live`; skip link; modal `role=dialog`; `aria-invalid` trên ô lỗi | `tr.clickable` có `onclick`: mỗi dòng có `<a>` thật cho bàn phím/middle-click |
| Tương phản | chữ ≥ 4.5:1 ở cả hai theme (kể cả `--text-3`, console) | — |
| Forms | `autocomplete` cho login/password, `autocomplete=off` cho ô khác; `spellcheck=false` cho tên host, địa chỉ, gói, cron, đường dẫn; `inputmode=numeric` cho ô số; kiểm min/max bằng JS kèm tên field (form `novalidate`); cảnh báo rời trang khi Settings chưa lưu | Dialog host/schedule đang gõ dở vẫn mất khi phiên hết hạn ([BACKLOG.md](BACKLOG.md) #18) |
| Typography | `…`, ngoặc kép cong trong câu hỏi xác nhận, `tabular-nums` | Thông điệp do **server** sinh giữ `'`/`"` thẳng |
| Theming | `color-scheme`, `<meta name="theme-color">` theo theme, `select` có nền/chữ tường minh | — |
| Touch | `touch-action: manipulation`, `overscroll-behavior: contain` cho modal/list/console | — |
| Hiệu năng | danh sách phân trang (≤ 200 dòng/trang ở UI, trang Jobs có tổng `X-Total-Count`) | Bảng không ảo hoá |
| Trình duyệt | đã kiểm Edge (Chromium); `100dvh`, `:has()`, `color-mix()` cần trình duyệt hiện đại | Firefox/Safari chưa kiểm có hệ thống |
