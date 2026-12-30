# 🎶Peto Bot

Bot Discord đa chức năng viết bằng Python, kết hợp nghe nhạc, tải media, trợ lý AI, gift code game và tìm ảnh Danbooru.

Bạn không thể tự host? mời bot về server của bạn 👉 [Add Pearto to your server](https://discord.com/oauth2/authorize?scope=bot&client_id=1516709319108726944&permissions=92224)

[![License](https://img.shields.io/badge/License-MIT-green.svg?style=for-the-badge)](LICENSE)

## ⚡Tính năng

### 🎶Nhạc

- Phát nhạc bằng tên bài hoặc link YouTube, SoundCloud, Spotify track.
- Điều khiển bằng nút bấm; hỗ trợ hàng chờ, lặp bài, tự phát bài liên quan, radio, lời bài hát và chế độ 24/7.
- Kênh lofi 24/7 (tùy chọn, một server): Peto phát kho nhạc có sẵn, nhường chỗ khi có người gọi nhạc rồi tự quay lại.
- Lưu bài yêu thích, playlist, lịch sử nghe và xem thống kê cá nhân/server.

### ⬇️Tải media

- `/download` tải MP3/MP4 từ YouTube, video không watermark hoặc ảnh TikTok, và video/ảnh/GIF từ X/Twitter.
- Chọn định dạng, chất lượng và nhận file qua panel riêng tư. File lớn có thể dùng liên kết tải tạm thời nếu đã cấu hình Download Gateway.
- Hỗ trợ video công khai dưới 60 phút; không hỗ trợ playlist, livestream, Facebook hoặc tải file Instagram.
- Quản trị viên bật/tắt `/download` bằng `/settings media` (mặc định bật trên server mới).

### 🔗Social Embed

- Hiển thị bài Pixiv, X/Twitter và Instagram thành bản xem trước dễ đọc ngay trong Discord; hỗ trợ cả Pixiv Ugoira.
- Cần quyền **Manage Messages** để ẩn bản xem trước mặc định. Thêm `fxignore` hoặc `peto-noembed` vào tin nhắn để bỏ qua.
- Công tắc riêng trên `/settings media` (độc lập với `/download`; mặc định bật trên server mới).

### 🤖Trợ lý AI

- Server mới mời Peto mặc định **tắt Chat AI**; quản trị viên bật bằng `/settings ai`. Server đã có bot giữ nguyên cấu hình cũ. Lệnh Danbooru `/art*` dùng công tắc riêng `/settings art`.
- `/settings features` — bảng tổng quan (Manage Server) xem trạng thái Chat AI / Media / Art / Moderation / Notifications và mở bảng chi tiết. Nhạc không có công tắc tắt.
- Khi Chat AI đang bật: nhắc `@Peto`, reply tin của bot hoặc dùng `/private` để trò chuyện, hỏi đáp và nhờ hướng dẫn cách dùng bot.
- Hỗ trợ tìm thông tin trên web, đọc link, ảnh và video ngắn tối đa 2 phút; tạo/sửa ảnh khi được yêu cầu.
- Quản trị viên chọn kênh, role và khả năng AI bằng `/settings ai`.
- **Kênh riêng cho Peto**: chọn chế độ này và một kênh trong `/settings ai`; ở kênh đó Peto đọc cả cuộc trò chuyện và tự góp lời, không cần tag. Kênh khác vẫn tag hoặc reply như thường.
- Đùa và roleplay 18+ chỉ có trong kênh đã bật giới hạn độ tuổi (Age-Restricted) của Discord; DM và kênh thường thì không. Không bao giờ có nội dung tình dục liên quan tới người dưới 18 tuổi.

### 🎟️Gift Code

| Game | Tự nhập code | Nhập thủ công |
| --- | --- | --- |
| Brown Dust 2 | ✅ | ✅ |
| NIKKE | ❌ | ✅ |
| Blue Archive | ❌ | ✅ |

- Xem code còn hiệu lực, đánh dấu code đã dùng và đăng ký DM khi có code mới, sắp hết hạn hoặc bản tổng hợp tuần.
- Brown Dust 2 hỗ trợ tự nhập code qua BD2 Pulse bằng nickname; không cần cung cấp mật khẩu game.

### ⛓️Moderation cho vui

- Mod phát gậy (`/warn`), cấm nói (`/mute`) hoặc bỏ tù (`/jail`) bạn bè. Đủ 3 gậy là vào tù 10 phút. `/hoso` hiện thẻ lý lịch của bất kỳ ai, kèm tiền án và lý do mod đã ghi.
- Tù nhân chỉ còn thấy kênh nhà tù và tự được thả khi hết giờ, kể cả sau khi Peto khởi động lại. Thoát server rồi vào lại vẫn phải ngồi tiếp.
- Tù nhân gõ `!đào` trong nhà tù để vượt ngục: 2% thoát ngay, bị tóm thì cộng 5 phút. Mỗi phút một lần, cộng tối đa 2 giờ mỗi án.
- Tù nhân chép đúng câu phạt ghi trên chủ đề kênh thì được giảm 1 phút, mỗi phút tính một lần, tối đa nửa án. Gõ `!án` để xem còn bao lâu; tin trả lời tự xóa sau 10 giây (cần **Manage Messages** để xóa cả tin `!án`).
- Trong nhà tù chỉ tù nhân, role mod và admin chat được; người khác chỉ vào xem. Tù nhân không gõ lệnh bot được, tag Peto thì Peto im. Đổi role mod xong thì bấm **Kiểm tra lại nhà tù**.
- Mở `/settings moderation` và bấm **Xây nhà tù**: Peto tạo role, kênh và ẩn các kênh khác với tù nhân. Role cũ của tù nhân được giữ nguyên.
- Peto cần **Manage Roles**, **Manage Channels**, **Timeout Members**. Không nhốt được chủ server và người có Administrator. Kênh mở riêng cho một role thì Peto khóa thêm cho đúng tù nhân đó và trả lại quyền cũ khi ra tù.
- Peto chỉ phạt khi mod dùng lệnh; chat với AI không phạt hay thả được ai.

### 🎭Bigdeck, bạn tù (tùy chọn)

Bot thứ hai chạy cùng Peto, chỉ trò chuyện trong kênh nhà tù. Bigdeck trả lời khi được tag, reply hoặc gọi "bigdeck", tự chen vào khi có chuyện đáng khịa (cách nhau ít nhất một phút) và ra chào người mới vào tù. Bigdeck dùng DeepSeek, biết tội và hạn tù của người đang nói nhưng không thể thả ai hay đổi án. Khi có người hỏi về học sinh Blue Archive, Bigdeck tra vũ khí, vai trò và skill EX từ dữ liệu [SchaleDB](https://schaledb.com), cập nhật mỗi ngày vào `blue_archive_students.json`. Đặt `JAIL_BOT_TOKEN` và `DEEPSEEK_API_KEY` trong `.env`, bật **Message Content Intent**, rồi cấp quyền View Channel, Send Messages và Read Message History ở kênh nhà tù. Muốn Bigdeck lâu lâu gửi ảnh reaction, bỏ ảnh vào `bigdeck_reactions/` với tên file mô tả lúc dùng và cấp thêm Attach Files. Gọi Bigdeck kèm một ảnh (PNG, JPG, GIF, WEBP dưới 10 MB) hoặc reply vào ảnh rồi gọi thì Bigdeck xem ảnh đó; ảnh khác trong kênh thì không. Tin nhắn gần đây trong kênh và ảnh Bigdeck được gọi xem được gửi tới DeepSeek; ảnh được thu nhỏ và bỏ thông tin ẩn như vị trí trước khi gửi.

### 🔫Sòng Buckshot (tùy chọn)

Tù nhân bấm **Ngồi vào bàn** trong kênh sòng để chơi Buckshot Roulette với Bigdeck: mỗi bên 5 máu, 9 loại đồ, từ lần nạp đạn thứ hai mới phát đồ. Thắng thì ra tù ngay, thua cộng 10 phút (tối đa 2 giờ mỗi án), nghỉ 2 phút giữa hai ván, bỏ bàn 2 phút là thua. Thứ tự đạn do code xáo và nhà cái không biết trước. Lời nhà cái viết sẵn, không gọi AI. Người không ở tù bấm vào thì được chơi thử: thắng thua không ảnh hưởng gì, bàn tự dọn sau 5 phút.

Đặt `JAIL_CASINO_CHANNEL_ID` trong `.env` (cần Bigdeck đang chạy) rồi chỉnh quyền kênh:

- Role **Tù nhân**: bật View Channel, Read Message History.
- **@everyone**: tắt Send Messages, Create Public Threads, Create Private Threads, Send Messages in Threads.
- Role của Bigdeck: bật View Channel, Send Messages, Read Message History.

### 🖼️Danbooru

- Tìm ảnh anime, hình nền và thông tin tác giả/nguồn ảnh. `/artecchi` và `/artnsfw` chỉ dùng trong kênh Age-Restricted/NSFW.
- Danbooru (`/art*`) là nhóm **Art** riêng, mặc định **bật** trên server mới; quản trị viên tắt/bật bằng `/settings art`. Không phụ thuộc Chat AI; server đã có bot giữ nguyên hành vi cũ.

### 🔎Tìm nguồn ảnh

- Dùng `/saucy` hoặc **Apps → Tìm nguồn ảnh** để mở các nút Google Lens, SauceNAO, IQDB, TinEye, Yandex và Bing. Bạn xem kết quả trực tiếp trên dịch vụ đã chọn.

## 🔧Yêu cầu

- Python 3.10 trở lên.
- FFmpeg có `libopus`, `libmp3lame` và gọi được bằng lệnh `ffmpeg`.
- Discord Bot Token.
- Tài khoản SuperGrok đã đăng nhập hoặc xAI API key.
- Kết nối internet tới Discord và các dịch vụ media/API liên quan.

## 🚀Cài đặt nhanh

### 1. Tạo môi trường Python

Windows PowerShell:

```powershell
git clone <repository-url>
cd Discord-Bot-Music-main
py -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
```

Linux/macOS:

```bash
git clone <repository-url>
cd Discord-Bot-Music-main
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
pip install -r requirements.txt
```

### 2. Cài FFmpeg

```powershell
# Windows
winget install Gyan.FFmpeg
```

```bash
# Ubuntu/Debian
sudo apt update && sudo apt install ffmpeg

# macOS
brew install ffmpeg
```

Kiểm tra bằng `ffmpeg -version`.

### 3. Cấu hình `.env`

```powershell
Copy-Item .env.example .env
```

Linux/macOS dùng `cp .env.example .env`. Điền tối thiểu:

```dotenv
DISCORD_TOKEN=discord_bot_token
XAI_MODEL=grok-4.7
```

Các tùy chọn quan trọng đã được chú thích trong `.env.example`.

Không commit `.env`, cookie, OAuth token hoặc database.

### 4. Đăng nhập SuperGrok

```bash
python -m xai_oauth login
python -m xai_oauth status
```

Token được lưu cục bộ và tự refresh. Nếu không dùng OAuth, đặt `XAI_API_KEY` trong `.env`.

### 5. Cấu hình Discord

Trong Discord Developer Portal:

- Nếu bật `WELCOME_ENABLED=true`, bật **Server Members Intent** tại trang **Bot**.
- Nếu bật `PRESENCE_TRACKING_ENABLED=true`, bật **Presence Intent** (và **Server Members Intent** nếu Welcome chưa bật) tại trang **Bot**.

1. Mời bot với scope `bot` và `applications.commands`.
2. Cứ cấp quyền mạnh nhất cho bot.

Custom embed Pixiv còn cần `PIXIV_PHPSESSID` trong `.env`. Chỉ sao chép **giá trị** cookie `PHPSESSID` từ phiên Pixiv của chính bạn; cookie này có quyền truy cập tài khoản nên tuyệt đối không gửi vào Discord hoặc commit lên Git.

### 6. Cookie YouTube (khi cần)

Khi YouTube yêu cầu đăng nhập/xác minh, xuất cookie định dạng Netscape vào `cookies.txt` tại thư mục gốc. File này không được commit.

## 🛠️Chạy bot

```bash
python bot.py
```

Trên Windows có thể chạy `run.bat`; script sẽ tự khởi động lại bot sau khi tiến trình dừng.

## 🎯Lệnh và chức năng

Gõ `/help` để xem hướng dẫn ngay trong Discord. Trong bảng dưới, `<...>` là thông tin bắt buộc, `[...]` là tùy chọn; nhập lệnh rồi chọn các ô Discord gợi ý.

### Phát nhạc và hàng chờ

Vào kênh voice trước khi phát nhạc; các thao tác quản lý hàng chờ yêu cầu bạn ở cùng kênh với bot.

| Lệnh | Chức năng |
| --- | --- |
| `/play <query>` | Phát nhạc theo tên/link hoặc thêm vào cuối hàng chờ. |
| `/search <query>` | Tìm bài trên YouTube và chọn từ 5 kết quả. |
| `/playnext <query>` | Đưa bài vào đầu hàng chờ để phát kế tiếp. |
| `/queue` | Xem bài đang phát và danh sách bài chờ. |
| `/pause` | Tạm dừng bài đang phát. |
| `/resume` | Tiếp tục bài đã tạm dừng. |
| `/next` | Bỏ qua bài hiện tại. |
| `/previous` | Phát lại bài trước. |
| `/remove <position>` | Xóa một bài theo số thứ tự trong hàng chờ. |
| `/move <from_position> <to_position>` | Chuyển bài sang vị trí khác trong hàng chờ. |
| `/shuffle` | Xáo trộn thứ tự các bài chờ. |
| `/clear` | Xóa hàng chờ, vẫn giữ bài đang phát. |
| `/stop` | Dừng nhạc, xóa hàng chờ và rời voice. |
| `/loop` | Chuyển giữa tắt lặp, lặp bài và lặp hàng chờ. |
| `/autoplay` | Bật/tắt tự phát bài liên quan khi hết hàng chờ. |
| `/247` | Bật/tắt chế độ ở lại voice khi không phát nhạc. |
| `/radio` | Chọn và nghe đài radio internet. |
| `/lyric` | Xem lời bài hát đang phát, mở bản đầy đủ hoặc dịch lời. |
| `/connect` | Gọi bot vào kênh voice của bạn. |
| `/leave` | Cho bot rời voice và xóa hàng chờ. |

### Thư viện, playlist và thống kê

| Lệnh | Chức năng |
| --- | --- |
| `/favorite` | Thêm hoặc bỏ bài đang phát khỏi danh sách yêu thích. |
| `/favorites` | Xem các bài bạn đã yêu thích. |
| `/recent` | Xem lịch sử nghe gần đây của server. |
| `/playlist create <name>` | Tạo playlist cá nhân. |
| `/playlist list` | Xem các playlist của bạn. |
| `/playlist add <name> [query]` | Thêm bài theo tên/link; bỏ trống để lưu bài đang phát. |
| `/playlist show <name>` | Xem danh sách bài trong playlist. |
| `/playlist play <name> [shuffle]` | Thêm playlist vào hàng chờ, tùy chọn xáo trộn. |
| `/playlist savequeue <name>` | Lưu các bài đang chờ vào playlist. |
| `/playlist share <name>` | Tạo mã để chia sẻ playlist. |
| `/playlist clone <code> <new_name>` | Sao chép playlist từ mã chia sẻ. |
| `/playlist import <name> <url>` | Nhập playlist từ YouTube. |
| `/playlist delete <name>` | Xóa playlist của bạn. |
| `/stats [days] [personal]` | Xem thống kê nghe nhạc của server hoặc riêng bạn. |
| `/wrapped` | Xem tổng kết nghe nhạc 30 ngày của server. |

### Tải media và công cụ ảnh

| Lệnh | Chức năng |
| --- | --- |
| `/download <link> [format]` | Mở panel tải media YouTube, TikTok hoặc X/Twitter; chọn tự động, MP3 hoặc MP4. Quản trị viên tắt/bật bằng `/settings media`. |
| `/art [tags]` | Tìm ảnh anime SFW trên Danbooru. |
| `/wallpaper [huong] [tags]` | Tìm hình nền ngang hoặc dọc. |
| `/artinfo <id>` | Xem tác giả, nguồn và tag của bài Danbooru; nội dung NSFW cần kênh phù hợp. |
| `/artecchi [tags]` | Tìm ảnh ecchi, chỉ trong kênh NSFW. |
| `/artnsfw [tags]` | Tìm ảnh 18+, chỉ trong kênh NSFW. |
| `/saucy <image>` | Mở các liên kết tìm nguồn từ ảnh đính kèm. |

Bạn cũng có thể nhấp phải tin có ảnh → **Apps → Tìm nguồn ảnh**.

### AI và quyền riêng tư

Server mới mời Peto mặc định tắt **Chat AI** (nhạc luôn sẵn sàng; `/art*` dùng `/settings art`). Quản trị viên bật Chat AI bằng `/settings ai`. Khi đã bật: nhắc `@Peto` hoặc reply bot để trò chuyện; nhấp phải tin nhắn → **Apps → Hỏi Peto** để nhờ giải thích, dịch hoặc tóm tắt. Ví dụ: `@Peto giải bài này`, `@Peto video này nói gì?`.

| Lệnh | Chức năng |
| --- | --- |
| `/private` | Mở cuộc trò chuyện riêng với Peto qua DM. |
| `/personalization` | Mở ô nhập riêng để tùy chỉnh cách Peto xưng hô và trả lời. Sau khi lưu, dùng bảng riêng để chỉnh sửa, bật/tắt hoặc xóa. |
| `/andanh` | Bật/tắt ẩn danh tại DM hoặc server hiện tại; không đọc/ghi trí nhớ dài hạn trong phạm vi đó. |
| `/resetmemory` | Xóa trí nhớ AI và hướng dẫn cá nhân hóa của bạn trên mọi server và DM. |

### Gift Code

| Lệnh | Chức năng |
| --- | --- |
| `/coupon codes <game>` | Xem code còn hiệu lực và chưa được bạn đánh dấu đã dùng. |
| `/coupon subscribe <game> [account_id] [auto_redeem]` | Đăng ký DM; có thể lưu UID/nickname và bật tự nhập code cho Brown Dust 2. |
| `/coupon unsubscribe <game>` | Hủy nhận DM và xóa hồ sơ đăng ký của game đó. |
| `/coupon subscriptions` | Xem các game và hồ sơ đã đăng ký. |
| `/coupon history <game>` | Xem lịch sử nhập code của bạn. |
| `/coupon preferences <game> [new_codes] [expiring] [digest]` | Chọn nhận code mới, cảnh báo hết hạn và bản tổng hợp tuần. |
| `/coupon used <game> <code>` | Đánh dấu code đã dùng để ẩn khỏi danh sách của riêng bạn. |

### Cấu hình và quản trị server

Các lệnh cấu hình cần quyền **Manage Server** hoặc chủ bot. Riêng `/resetmemoryall` yêu cầu **Administrator** của server.

| Lệnh | Chức năng |
| --- | --- |
| `/settings features` | Tổng quan trạng thái Chat AI, Media, Art, Moderation và Notifications; mở bảng chi tiết. Manage Server; ephemeral. Không có công tắc tắt nhạc. |
| `/settings notifications <feature> <target>` | Chọn kênh, role và bật/tắt thông báo gift code theo game. |
| `/settings ai [capability]` | Bật/tắt Chat AI, chọn kênh/role, chế độ trò chuyện, các khả năng và giới hạn chống spam. Server mới mời mặc định tắt Chat AI. |
| `/settings art` | Bật/tắt lệnh Danbooru `/art*` trên server. Mặc định bật trên server mới; không phụ thuộc Chat AI. |
| `/settings media` | Bật/tắt `/download` và social embed (Pixiv / X·Twitter / Instagram) trên server. Hai công tắc độc lập; mặc định bật trên server mới. |
| `/settings moderation` | Xây nhà tù, chọn role mod và bật/tắt moderation. Báo quyền Peto còn thiếu. |
| `/resetmemoryall` | Xóa lịch sử AI trong server hiện tại; giữ trí nhớ cá nhân dùng chung và dữ liệu ở nơi khác. |

### Moderation

Dùng được khi có quyền **Timeout Members** hoặc role mod đã chọn. Thời gian viết kiểu `10m`, `2 giờ`, `1 ngày` (mặc định 10 phút, tối đa 28 ngày).

| Lệnh | Chức năng |
| --- | --- |
| `/warn <member> [reason]` · `/unwarn <member>` | Phát hoặc gỡ một gậy; đủ 3 gậy vào tù 10 phút. |
| `/jail <member> [duration] [reason]` · `/unjail <member>` | Bỏ tù hoặc thả sớm. |
| `/mute <member> [duration] [reason]` · `/unmute <member>` | Cấm nói bằng timeout của Discord hoặc cho nói lại. |
| `/hoso [member]` | Xem thẻ lý lịch kèm tiền án; ai cũng dùng được. |

### Công cụ dành cho chủ bot

| Lệnh | Chức năng |
| --- | --- |
| `/blacklist <user>` | Chặn một người sử dụng chat AI với Peto. |
| `/unblacklist <user>` | Bỏ chặn quyền chat AI. |
| `/resetmemoryglobal` | Xóa toàn bộ trí nhớ AI và hướng dẫn cá nhân hóa của mọi người trên mọi server và DM. |
| `/coupon add <game> <code> <rewards> [expiration] [source]` | Thêm gift code, phần thưởng, hạn dùng và nguồn; gửi thông báo code mới. |
| `/coupon remove <game> <code>` | Ngừng hiển thị một gift code. |
| `/coupon status` | Xem trạng thái hệ thống gift code. |
| `/welcome preview` | Xem trước lời chào thành viên mới. |

### Trợ giúp và kết nối

| Lệnh | Chức năng |
| --- | --- |
| `/help` | Mở bảng trợ giúp có danh mục và nút chuyển trang. |
| `/latency` | Kiểm tra độ trễ kết nối tới Discord. |

## 🧠Trí nhớ và quyền riêng tư

- Trí nhớ cá nhân gắn với Discord `user_id` và theo người dùng giữa DM/các server.
- Hướng dẫn trong `/personalization` dài tối đa 1.500 ký tự, dùng chung cho chat với Peto và **Apps → Hỏi Peto**. Yêu cầu trong lượt chat hiện tại ưu tiên hơn tùy chọn đã lưu. Peto gửi hướng dẫn đang bật đến Grok để tạo câu trả lời.
- Cá nhân hóa tạm ngưng ở nơi bạn bật Ẩn danh hoặc server tắt trí nhớ cá nhân. Nếu server tắt trí nhớ, bạn vẫn có thể chỉnh hướng dẫn trong DM với Peto.
- Câu “hãy nhớ…”, “ghi nhớ…” hoặc “chốt từ giờ…” ghim cả ngữ cảnh liên quan.
- Trí nhớ dài hạn lưu từng ý riêng. Peto chỉ thêm ý mới khi chỉ ra được câu chính bạn đã nói, và chỉ bỏ ý cũ khi bạn đính chính hoặc bảo quên.
- Lịch sử gốc trong `bot_memory.db` không tự bị cắt; chat thường chỉ gửi một cửa sổ gần cho Grok để giữ tốc độ.
- Khi hỏi “Bot còn nhớ…?”, bot mới tìm sâu trong kho của đúng người đó bằng SQLite cục bộ.
- Peto nhắn ngắn, vui như một người bạn trong server, dùng emoji, kaomoji, emote riêng của server và đôi khi thả GIF anime (lấy từ nekos.best, không cần API key).
- Tính cách nằm trong prompt lõi; hướng dẫn toán và ảnh chỉ được ghép khi đúng ngữ cảnh. Console ghi token và thời gian của từng lượt xAI để theo dõi chi phí thực tế.
- Grok tự tìm web và đọc trang khi câu hỏi cần thông tin mới, rồi dẫn link nguồn trong câu trả lời.
- Mọi lượt gọi Grok 4.7 đều dùng reasoning `low` để trả lời nhanh, kể cả tìm web, kỹ thuật và toán.
- `/andanh` chỉ giữ ngữ cảnh tạm trong RAM và không đọc/ghi trí nhớ dài hạn.
- `/resetmemory` xóa dữ liệu của người gọi; lệnh admin/chủ bot có phạm vi rộng hơn như tên lệnh mô tả.

## Download Gateway (tùy chọn)

Gateway cho file vượt giới hạn Discord chạy tại `127.0.0.1:8765`; Cloudflare Tunnel ánh xạ domain tải về cổng này.

## Presence Gateway (tùy chọn, peagy.com)

Peto có thể mirror Discord presence của allowlist nhỏ (mặc định chỉ PeagyKyo) cho trang cá nhân **peagy.com**:

| Browser (same-origin) | Upstream (Peto) |
| --- | --- |
| `GET /api/presence/health` | `http://127.0.0.1:8767/api/presence/health` |
| `GET /api/presence/users/<id>` | `http://127.0.0.1:8767/api/presence/users/<id>` |

- Bật bằng `PRESENCE_TRACKING_ENABLED=true` và `PRESENCE_ALLOWLIST_IDS=…` (xem `.env.example`).
- Gateway chỉ nghe loopback; Caddy thêm `handle /api/presence* { reverse_proxy 127.0.0.1:8767 }` **trước** `file_server`, không strip path.
- Không nhúng bearer token vào JS công khai. `PRESENCE_GATEWAY_TOKEN` chỉ dùng khi muốn khóa thêm cổng nội bộ.
- Sau restart, cache trống đến khi có `PRESENCE_UPDATE` kế tiếp. Sample HTML: `scripts/manual/presence_widget_sample.html`.

## Dữ liệu được tạo khi chạy

| Đường dẫn | Nội dung |
| --- | --- |
| `bot_memory.db` | Lịch sử và trí nhớ AI theo người dùng |
| `music_library.db` | Favorites, playlist và lịch sử nghe |
| `coupon_codes.db` | Gift code, hồ sơ nickname/UID, lịch sử redeem, đăng ký DM và trạng thái chống gửi trùng |
| `guild_settings.db` | Notification và chính sách AI riêng theo `guild_id` |
| `moderation.db` | Cài đặt moderation, án tích và tù nhân đang ngồi tù theo server |
| `audio_cache/` | Cache âm thanh đã xử lý |
| `lofi_music/` | Kho nhạc của kênh lofi 24/7, tạo bằng `scripts/manual/build_lofi_library.py` |
| `temp_downloads/` | File tải tạm thời |

Khi tạo cache, Peto đo nhanh bằng `ebur128`. Bài có đủ khoảng dư ở đỉnh âm và dải âm lượng phù hợp được chỉnh bằng gain cố định trước khi mã hóa Opus 160 kbps. Với bài sát ngưỡng hoặc cần xử lý động, Peto đo lại bằng `loudnorm` để lấy đúng offset cho mục tiêu −16 LUFS.

Queue, loop, autoplay và 24/7 nằm trong RAM nên mất khi restart. Database, playlist, favorites và trí nhớ AI vẫn còn.

Khi tìm bài bằng tên hoặc phát một track Spotify, Peto nhớ video YouTube đã chọn trong `music_library.db`. Gõ lại cùng từ khóa (có thể đổi hoa/thường hoặc khoảng trắng) hoặc gửi lại cùng track Spotify sẽ phát từ file Opus nếu file vẫn còn. Nếu cache đã bị dọn, Peto tìm lại và cập nhật kết quả. Với track Spotify ngắn đứng đầu hàng đợi, Peto có thể tìm và tải trước bản YouTube trong lúc phát bài hiện tại. Trình phát dùng lại video đã chọn.

Với bài Spotify cũ trong playlist hoặc Favorites, nếu video YouTube bị gỡ hoặc bị chặn ở khu vực của bot, Peto tìm lại theo tên bài và nghệ sĩ. Sau khi phát được bản thay thế, Peto nhớ video đó cho lần sau. Khi mở link YouTube từ cache, Peto dùng thời lượng của video nếu đã biết, kể cả khi bản Spotify ngắn hơn.

Nếu YouTube không trả kết quả cho một bài Spotify, Peto thử tìm thêm một lần bằng tên bài. Nếu vẫn không có bản phát được, Peto báo lý do trong kênh và chuyển sang bài kế tiếp hoặc báo hàng đợi đã hết.

Khi khởi động bản cập nhật, Peto tự sửa một lần các ký tự HTML còn sót trong metadata Spotify đã lưu. Cache âm thanh hiện có vẫn dùng được.

Để ưu tiên chất lượng nhạc, đặt `PETO_CACHE_OPUS_COMPLEXITY=10` trong `.env` (hoặc bỏ trống để dùng mặc định FFmpeg). Khi bài ngắn chưa có cache, Peto đo âm lượng rồi phát từ các gói Opus đầu tiên trong lúc FFmpeg tiếp tục mã hóa. Lượt nghe khác có thể dùng chung lần mã hóa với vị trí đọc riêng. File cache chỉ xuất hiện sau khi mã hóa thành công. Thay đổi mức encoder chỉ áp dụng cho cache tạo mới.

Các kiểm tra mạng thủ công nằm trong `scripts/manual/`; chúng không chạy cùng bot.

## Xử lý lỗi nhanh

- **Không nhận `ffmpeg`:** mở terminal mới và chạy `ffmpeg -version`.
- **AI chưa đăng nhập:** chạy `python -m xai_oauth login` rồi `python -m xai_oauth status`.
- **OAuth 403/429:** kiểm tra gói/quota SuperGrok hoặc dùng `XAI_API_KEY` dự phòng.
- **YouTube lỗi:** bot tự thử client kế tiếp trong `YTDLP_YOUTUBE_CLIENT`. Khi VPS đã dùng WARP qua `YTDLP_PROXY`, đặt `YTDLP_YOUTUBE_DIRECT_FALLBACK=true` để thử lại qua IP trực tiếp của VPS sau bot-check/403/429; tuyến trực tiếp không dùng cookie. Sau đó có thể bật `YTDLP_SOUNDCLOUD_FALLBACK=true` và `YTDLP_AUDIUS_FALLBACK=true`; hai nguồn ngoài YouTube chỉ stream trực tiếp, dùng chung `YTDLP_AUDIO_FALLBACK_TIMEOUT_SECONDS` và không tạo audio cache. Nếu mọi tuyến đều lỗi, kiểm tra WARP/BgUtils rồi cập nhật các gói trong `requirements.txt`.
- **TikTok extractor lỗi:** cập nhật `yt-dlp`; bot tự thử TikWM khi nguồn chính thất bại.
- **Không thấy slash command:** kiểm tra scope `applications.commands`, quyền bot và log đồng bộ lệnh.
- **Discord báo reconnect rồi `RESUMED`:** thường là lỗi mạng tạm thời, không phải bot crash.

## Bảo mật và sao lưu

- Không chia sẻ Discord token, API key, cookie, `.xai_tokens.json` hoặc database.
- Nếu bí mật từng xuất hiện công khai, hãy rotate/reset ngay tại dịch vụ tương ứng.
- Sao lưu `bot_memory.db`, `music_library.db` và `coupon_codes.db` trước khi chuyển máy.

## 🤝Ghi nhận

- Ryuz-V
- rapi-bot - mascarell

## 📄 License

Dự án này được phân phối dưới giấy phép MIT.

---

**Made by [PeaGy](https://github.com/PeaGy)** ❤️
