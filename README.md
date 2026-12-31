# 中国农业大学 · 个人成绩监控

只面向**中国农业大学教务系统（强智）**的单人本机成绩监控。登录、抓取、过程分、两份官方成绩单 PDF 与 CSV 归档逻辑沿用旧版 `jw_client`，重构后改为浏览器配置、本机保存、定时检查与邮件提醒。

仓库不包含任何真实学号、密码、邮箱授权码、Cookie 或个人成绩；首次打开时全部由使用者自行填写，配置只保存在本机 `data/` 目录。

## 快速开始

1. 安装 Python 3.10+，在项目目录创建虚拟环境并安装依赖：

   ```console
   python -m venv .venv
   .venv\Scripts\python.exe -m pip install -r requirements.txt
   ```

2. 双击 `start.bat`，或执行 `.venv\Scripts\python.exe -B -m grade_watch`。浏览器默认打开 `http://127.0.0.1:8770`。

3. 点击「配置我的账号」，填写本人学号、密码与检查频率。默认登录方式为「自动识别」，会先尝试教务直登，失败后尝试统一身份认证（CAS）。保存前会真实登录并试读一次，确认能看到课程后再保存。

4. 保存并开启监控。默认每 15 分钟检查一次，连续 2 次结果一致才确认变化；电脑休眠或程序关闭时不会检查。

短信/邮件提醒为可选项：在「邮件通知」中填写收件邮箱、发件账号（如 QQ 邮箱）、SMTP 授权码，先发送测试邮件，再保存。

## 功能

- 强智教务直登与 CAS 统一身份认证，沿用旧版 `cau_client.py` 的登录与重定向处理。
- 每次成功检查自动生成：成绩 CSV、成绩 HTML、百分制成绩单 PDF、等级制成绩单 PDF，并保留最近版本，可在首页下载。
- 解析单门课程的过程分（平时 / 期末）。
- 首次成功只建立基线，不发送通知；之后变化需经确认轮次才写入「变化记录」。
- 检查失败时保留原成绩，不把失败当作变化；邮件发送失败进入独立队列重试，不回滚成绩。
- 更换账号或登录方式会清空旧基线与待发通知，避免混用不同人的成绩。
- 支持校外访问时填写学校 VPN 提供的本地 HTTP/SOCKS 代理；程序不会启动或修改 VPN。

## 配置与隐私

- 仅监听 `127.0.0.1`，没有公网登录与多用户功能，不适合暴露到公网或多人共用。
- 配置、成绩、变化记录、发件队列、归档文件都在本机 `data/`（已加入 `.gitignore`）。其中保存的密码为明文，请勿提交或分享该目录。
- 页面「设置 → 清空本机数据」可删除账号、密码、成绩、变化记录与归档。
- 不希望密码落盘：可在启动环境中设置 `GRADE_WATCH_PASSWORD` / `GRADE_WATCH_SMTP_PASSWORD`（配合 `GRADE_WATCH_PASSWORD_SCOPE` 限定账号与登录方式），并在页面勾选清除已保存密码。环境变量需在启动环境中自行移除。
- 更详细的隐私与边界说明见 [docs/DESIGN.md](docs/DESIGN.md)。

## 运行与测试

```console
.venv\Scripts\python.exe -B -m grade_watch
.venv\Scripts\python.exe -B -m unittest discover -s tests -v
node --check web/app.js
node --check web/setup.js
node --check web/dashboard.js
python -B -m tests.browser_smoke
```

离线测试使用模拟教务与 SMTP，不访问学校；浏览器冒烟测试需要本机安装 Playwright 与 Chrome，会在 `.test-work/` 下的临时目录启动本机服务并完整走一遍配置、验证、变化确认、CSV 导出、清空数据与邮件测试。

## 目录结构

```text
grade_watch/
  __main__.py / server.py   本机 HTTP 服务与桌面启动入口
  engine.py                 定时检查、快照确认、变化记录与邮件队列
  config.py                 单人配置、校验、环境凭据与本地持久化
  setup.py                  设置诊断、教务探测与邮件测试
  cau.py                    农大配置判断与安全错误映射
  cau_client.py / cau_des.py  旧版强智教务客户端（原样沿用）
  adapters/jw_client.py     登录、成绩解析、过程分与四件套归档
web/                        原生 HTML/CSS/JS 前端，无构建步骤
tests/                      离线单元测试与可选的浏览器冒烟测试
docs/DESIGN.md              架构、边界与隐私说明
```
