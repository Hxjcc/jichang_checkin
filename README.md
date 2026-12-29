# 通用机场签到😍<br/>
>只要机场网站''' Powered by SSPANEL ''',就可以进行签到。要确认是否是''' Powered by SSPANEL '''，在机场首页滑倒最底端就可以看到。例如：
![Y0}SY$J`8837H8T5GXM1DZY](https://user-images.githubusercontent.com/21276183/214764546-4f66333a-cb9b-420e-8260-697d26fb4547.png)
## 作用
>每天进行签到，获取额外的流量奖励

## 推送方式
  🚀🚀该脚本采用的是<a href = 'https://sct.ftqq.com/r/5126'>Server酱</a>的推送方式，如果不需要推送，就下面的SCKEY参数的值设置为<b>空</b>就行

# 部署过程
 
1. 右上角Fork此仓库
2. 然后到`Settings`→`Secrets and variables`→`Actions` 新建以下机密：

| 参数   | 是否必须  | 内容  | 
| ------------ | ------------ | ------------ |
| CONFIG| 是  | 账号密码  |
| SCKEY  | 否  | Sever酱秘钥  |
| MAIL_AUTHCODE | 否* | 邮箱授权码/应用密码，用于自动读取登录邮箱验证码 |
| MAIL_USER | 否  | 邮箱账号，默认与登录账号相同 |
| IMAP_HOST | 否  | IMAP 服务器地址，一般可自动识别，识别不了时手动填写 |
| MAIL_SENDER | 否  | 验证码邮件的发件人，默认 no-reply@ikuuu.cc |
<br/>
<b>其中URL的值必须是机场网站的地址，例如：https://example.com</b>,尾部不要加''' / '''号 config写法：一行账号一行密码

3. 到`Actions`中创建一个workflow，运行一次，以后每天项目都会自动运行。<br/>
4. 最后，可以到Run sign查看签到情况，同时也会也会将签到详情推送到Sever酱。

## 定时触发说明

GitHub Actions 的 `schedule` 是“尽力而为”：高峰期可能延迟几分钟到几小时，负载过高时甚至会丢弃当天的触发。
所以工作流每天安排了 3 个时段（北京时间 00:10、08:10、16:10）：

- 正常情况下 00:10 那次就会完成签到；
- 如果 00:10 被延迟或丢弃，后面的时段会补上；
- 同一天后面的运行如果发现“已签到”，只会在日志里记录，不会重复推送 Server酱。
- 脚本在任一账号登录或签到失败时会返回非零退出码，GitHub Actions 会把本次运行标红（失败），方便及时发现并补跑；不会再用绿色的 `success` 掩盖登录失败。

如果某天三次都被延迟到跨天，仍然可能漏签；要完全固定时间，需要改用外部定时器触发 `workflow_dispatch`。

> 注意：公开仓库连续 60 天没有提交等活动时，GitHub 会自动禁用 `schedule`。
> 如果发现完全不跑了，到 Actions 页面重新启用 workflow，或者先推一个提交。

## 登录验证码

iKuuu 使用 GeeTest（极验）v4「自适应」验证：请求里的 `risk_type` 会被服务端忽略，
实际下发的 `icon`（图标点选）、`word`（文字点选）、`nine`（九宫格点选）由服务端随机决定，三类大约各占三分之一。

> 为什么旧版会失败：极验 2026 年 12 月把前端构建升级到了 `v1.9.10-e97d6e`（并持续滚动更新），
> 而 GeekedTest 仍写死 12 月初旧构建的 `lib_key`（`BHGy`）和 `lot` 映射，且不发送点击轨迹 `td`/`td_sign`
> 和 `nd`/`tc`/`cd`/`ce` 探针字段——坐标识别对了也会在机房 IP（如 GitHub Actions）上被判 `result: fail`。
> 同时旧代码完全跳过 `nine`、本地识别失败也会扣减 5 次重试额度，导致重试很快耗尽。

脚本现在使用自包含的 `gt4/` 引擎，不再依赖克隆 GeekedTest：

1. **现代协议层（`gt4/protocol.py`）**：按 `/load` 返回的 `static_path` 匹配对应构建的 `lib_key` / `abo` / `biht`，
   每次运行还会自动从上游每日更新的配置仓库同步最新参数（拉取失败自动回退到仓库内置配置）；支持 `pt` 0/1/2 加密，
   携带鼠标点击轨迹 `td` 和 `td_sign`。
2. **三类本地 ONNX 模型求解（`gt4/solvers.py`，纯 CPU 推理）**：
   - `icon`：自动区分方向型（YOLO + 方向映射）和相似型（YOLO 检测 + Siamese 旋转 TTA 特征匹配）；
   - `word`：YOLO 定位字框 + PP-OCRv6 单字峰值帧 CTC 后验向量匹配 + 全局最优指派；
   - `nine`：**不再跳过**，用 MobileCLIP-S0 视觉语义向量匹配提示线稿与九宫格照片，并结合同类组合的内聚度选出 `nine_nums` 个格子；
   - 若极验改回 `ai` 无感验证，也支持直接按无感提交。
3. **实测通过率**（针对 iKuuu 当前 `CAPTCHA_ID` 在线提交 `/verify` 统计）：
   - 单题首次提交通过率：`icon` 相似型 **24/24（100%）**，`nine` **30/30（100%）**，`word` 优化后 **18/20（90%）**；
   - 完整 `solve_captcha()` 混合流程连续 10 次：**10/10 全部首次提交通过**，平均约 **0.6 秒/次**；
   - 本地识别失败（如检测框不足）只换图，**不消耗** `MAX_CAPTCHA_SOLVES` 提交次数；遇到 `forbidden`（IP 风控）或 HTTP 429 会自动延长冷却。

模型首次运行从 HuggingFace 自动下载（带 SHA256 校验），缓存在项目根目录 `.gt_cache/`；
GitHub Actions 已通过 `actions/cache` 持久化该目录，日常运行只需几秒恢复缓存，不会重复下载。

相关参数（可作为机密添加，不填用默认值）：

| 参数 | 默认 | 说明 |
| ------------ | ------------ | ------------ |
| MAX_CAPTCHA_LOADS | 50 | 最多取多少张验证码（含被跳过的其它类型） |
| MAX_CAPTCHA_SOLVES | 10 | 最多向极验提交多少次验证结果（本地识别失败不计入） |
| CAPTCHA_ATTEMPT_INTERVAL | 1.5 | 每次尝试之间的基础间隔（秒），自动加随机抖动 |
| GT_MODEL_CACHE | `.gt_cache` | 自定义 ONNX 模型缓存目录（可选） |

> 第三方说明：`gt4/` 协议、轨迹与部分模型推理代码适配自 `wulu007/geetest-bypass`（许可全文见 `gt4/LICENSE.geetest-bypass`）；
> 检测与文字识别模型来自 `wulu007/gt` 与 `PaddlePaddle/PP-OCRv6_small_rec_onnx`（相关声明见 `gt4/NOTICE.word`），
> 九宫格语义匹配模型来自 `Xenova/mobileclip_s0`（Apple MobileCLIP，版权归原权利人所有）。模型均运行时下载，不随仓库分发。

## 登录邮箱验证码（重要）

iKuuu 在 2026 年 9 月新增了登录邮箱验证：当登录来自陌生 IP（例如 GitHub Actions 的美国 IP）时，
站点会向账号邮箱发送一个 8 位验证码，要求验证后才能登录，日志表现为：

```text
{"phase":"email_code","result":"verification_required","msg":"为保护账号安全，本次登录需要邮箱验证..."}
```

此时脚本无法只靠账号密码登录，需要配置 `MAIL_AUTHCODE`，让它连上邮箱（IMAP）自动读取这个验证码：

1. 登录你的邮箱网页版，在设置中开启 **IMAP/SMTP 服务**
2. 生成一个 **授权码**（QQ/163/126 叫授权码，Gmail 叫应用专用密码），注意不是网页登录密码
3. 把授权码填到仓库的 `MAIL_AUTHCODE` 机密里

支持的邮箱会自动识别 IMAP 服务器：QQ/Foxmail、163、126、yeah.net、Gmail、Outlook/Hotmail、
Yahoo、iCloud、Sina、Sohu、139、阿里云邮箱。其他邮箱需要额外填写 `IMAP_HOST`。

脚本判断"哪封是新邮件"的规则是：**发件人是 `no-reply@ikuuu.cc`（或站点域名）**、
发送时间在本次登录前后，并且正文里有 8 位数字。实测邮件长这样：

```text
发件人：no-reply@ikuuu.cc
主题：  iKuuu VPN- 异常登录验证
正文：  以下8位数字是邮箱验证码，请在网站上填写以通过验证 …
        95887907
```

等 60 秒还没收到本站发件人的邮件时，才会放宽到"任意含 8 位数字的新邮件"，
以免站点更换发信地址后失效。脚本还会自动扫描垃圾邮件目录（IMAP `\Junk` / `\Spam` 标记）。

如果验证码邮件进了垃圾箱，可以把 `IMAP_FOLDER` 机密设为垃圾箱目录名；等待超时时间可用
`EMAIL_CODE_TIMEOUT` 调整（默认 180 秒）。

脚本还用 IMAP 的 **UID 做基线**：提交密码前先记下各邮件目录当前的最大 UID，之后只接受比它更大的邮件。
这样不会误读上一轮遗留的验证码邮件（那会导致站点回 `invalid_code`、白跑一次重试）。
已经提交过且被拒绝的验证码也会被记住，不会重复提交同一个。

> 注意：实测从国内家庭宽带的 IP 登录**同样会触发**邮箱验证，所以"换国内 IP 就能绕过"并不可靠，
> 配置邮箱读取是目前唯一稳定的方案。

### 站点发不出验证码邮件时（反向邮箱验证）

有时站点自己发不出验证码邮件（日志里是 `email_send_failed`、`code_sent:false`）。
这时脚本会自动改用站点自己提供的备用方式——**用你的邮箱给站点发一封指定内容的邮件**：

1. 脚本向站点申请：拿到 `verify_id`（形如 `[[xxxx-xxxx-...]]`）和收件地址 `verify@ikuuu.pro`；
2. 通过 SMTP 用账号邮箱把 `verify_id` 作为**标题和正文**发给该地址；
3. 脚本每 3 秒问一次站点是否收到，收到即完成登录。

所以 `MAIL_AUTHCODE` 除了读信（IMAP），也会用来发信（SMTP）。常见邮箱的 SMTP 服务器会自动识别，
自建邮箱可以再加这两个机密：

| 参数 | 默认 | 说明 |
| ------------ | ------------ | ------------ |
| SMTP_HOST | 自动识别 | SMTP 服务器地址 |
| SMTP_PORT | 465 | 465 走 SSL，其它端口走 STARTTLS |
