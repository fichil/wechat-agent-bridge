# 自动生产部署

推送 main 和拉取请求均通过 production.yml 执行校验，没有生产部署步骤。部署只使用人工发布、标为 Latest 且有校验记录的正式主程序包。普通便携版由用户确认升级。

## 发布主程序与插件

1. 在 main 运行 **Prepare GitHub Release**，输入未使用的正式版本号和中文说明。工作流固定触发提交，运行测试、构建 Windows ZIP，校验清单与回下载的草稿附件，另存三份文件的 SHA-256 到 Actions 制品 `approved-vX.Y.Z`。保留期 90 天。不要手工替换附件。
2. 核对版本、目标提交、兼容性、更新说明和验收结果，再手动将草稿发布为 Latest 正式版。**Deploy approved Windows release** 核对标签指向、成功的发布工作流、验收记录和公开下载内容。即便 main 后续有更新，也按已验收的标签提交部署。缺件、被替换、预发布、过期验收记录或非 Latest 均不能部署。
3. 首次部署失败后先检查状态、回退记录和原因。需要重试时从 main 手动运行部署工作流，输入原标签。流程复用原包。故障修复涉及代码变化时使用新版本。
4. Vidu 使用 **Vidu recognition plugin** 工作流，输入独立版本号，核对 `vidu-vX.Y.Z` 草稿中的 JSON 清单和 ZIP 后手动发布。不要设置为 Latest。插件标签不会触发主程序部署。插件接口版本为 1，兼容时由用户决定是否更新。已安装插件不兼容时，优先恢复兼容的缓存版本，否则取兼容发行包自检后切换。无插件时不自动安装。


## 首次接入

固定安装目录为 `C:\Apps\WeChatAgentBridge`，其中 `releases/<commit>` 存放不可变程序包，`data` 保存原有私人数据，`controller` 保存独立部署控制器及 Python 运行时，`inbox`、`status`、`backups` 分别保存上传、发布状态和冷备份。普通 ZIP 用户仍使用包内 data。

1. 在 GitHub 创建 production Environment，允许正式版标签 v* 和手动重试使用的 main。配置 `DEPLOY_HOST`、`DEPLOY_USER`、`DEPLOY_PORT`、`DEPLOY_SSH_KEY` 和 `DEPLOY_KNOWN_HOSTS` Secrets。主机公钥从受信任的服务器取得。专用 SSH 私钥不入库、不打印。
2. 在固定目录放置 `installation.json`（`{"version":1,"repository":"fichil/wechat-agent-bridge"}`）、`controller/deploy.py` 及已验证便携包的 `controller/runtime`，复制 deploy 目录中的三个运行脚本及安装脚本。管理员只通过已有 SSH 传输这些文件。服务器在停机前再次核对 Latest 标签、目标提交与 ZIP 摘要，跳过过期请求。
3. 以微信所属 Windows 用户注册任务：`install-tasks.ps1 -InstallRoot C:\Apps\WeChatAgentBridge -UserName <微信用户>`。运行、部署、控制台三个任务均使用 InteractiveToken，不保存登录密码，不安装自动登录；运行任务持续托管 supervisor，部署任务独立执行切换，`WeChatBridge-Console` 独立托管托盘控制台。
4. 执行 `controller/runtime/python.exe controller/deploy.py bootstrap --root C:\Apps\WeChatAgentBridge --source <原便携包目录>`。命令提交首次接入请求，由桌面部署任务验证原包、正常关闭旧启动器并停止后台、校验复制数据，再通过独立运行任务启动原版本。原目录保持为恢复副本。迁移不得使用导入功能替代同机接入，以免撤销会话或丢弃队列。
5. 在隔离的运行机验证新旧版本对当前数据库、手动暂停和发送队列的兼容性。确认 GitHub Environment 允许正式版标签，检查生产凭据，再按上面的草稿流程发布。旧的 AUTO_DEPLOY_ENABLED 变量不再参与判断。

登录用户退出时计划任务无法运行；请求保持排队，用户下次登录后处理。微信需已安装并登录。不要将后台或部署控制器作为 OpenSSH 的常驻子进程启动。

CI 使用固定版本的 AsyncSSH 进行 SFTP 上传，严格核对主机密钥。程序包和控制器共享 90 分钟传输预算；连续 5 分钟没有数据进展会重连，最多重连 3 次。临时文件按目标和内容摘要区分，重连前逐字节验证已上传前缀，完成后读回校验大小及 SHA-256，再改名为控制器接收的文件。任一上传或校验失败均不更新控制器、不提交部署请求。

CI 上传程序包后，先核对同一提交清单中的部署控制器 SHA-256，在安装锁内原子更新独立控制器并保留旧源码副本，再提交部署请求；正在执行的部署不会被替换。这样旧控制器首次升级也能使用新版的健康等待预算。后台冷启动允许 10 分钟，部署器的启动健康等待为 12 分钟，以容纳较大归档在低内存服务器上的完整性检查；进程提前退出仍立即失败，完整性验证不跳过。

托盘版本首次由旧控制器部署时，新 supervisor 在部署事务完成后补齐控制台任务、稳定入口和桌面快捷方式。此过程不重启业务。控制台关闭窗口会隐藏到托盘，部署通过本机窗口通知正常退出；正在重置密码或迁移数据时等待或报告阻塞，不强杀。新旧版本切换和失败回退保留对应入口；不支持托盘的旧包始终可见打开。`launcher_protocol: 1` 是便携清单中的控制台能力标记，不改变数据 schema 或公开 API。

## 发布与回退

包经过 SHA-256、提交、文件白名单和逐文件校验后才切换。部署前检查空间、现有程序漂移和数据库。schema 9→10 使用两阶段发布：先部署仍创建 v9、但支持读取 v10 的兼容版本，随后才允许功能版本升级。包清单通过 `database_compatible_schemas` 声明可读取的输入版本，通过 `database_output_schemas` 声明启动后的允许版本；缺少声明的旧包只能读取其原始 schema。部署器在停机前验证上一版可读取候选目标 schema，失败不停止当前服务。回退保留最新数据库，不向不兼容旧版降级。

带 agent_protocol 的版本先停止接收新任务并等待 AI、合成和微信发送子进程退出。超时取消切换，回退时记录 last-rollback.json。后台通过原正常停止入口退出，等待预算 34 分钟；不强杀微信或在途发送。HTTP/WebSocket 请求的退出等待上限为 15 秒，随后才进入应用生命周期的业务收尾；此上限不缩短 AI 和发送工作线程的正常收尾时间。停机后复制运行数据，校验两套 SQLite 与文件哈希。固定安装模式将 `data/migration-backups`、`data/maintenance-backups` 作为独立历史档案保存，发布备份引用这些档案，不再重复复制；其他 data 文件仍完整备份，空间预检采用相同范围。便携版备份仍复制整个 data。新版本先受 `deployment-hold.json` 阻挡，不启动同步、模型或发送调度；确认进程身份、健康接口、静态登录页、匿名业务接口 401 及数据库后删除阻挡，后台自动启动业务和就绪检查。

角色卡演进的 v11→v12 同样使用两阶段发布：先安装仍创建 v11、支持读取 v12 的兼容版，并由它更新独立部署控制器；确认上线后才发布升级到 v12 的功能版。兼容包声明输入 v9–v12、输出 v11/v12，功能包声明输出 v12。兼容版保留角色卡派生关系及绑定，在模型请求中强制关闭改卡权限，兼容新版三个字符串的响应和已有请求快照；普通聊天、记忆及发送队列继续使用当前数据。回退不得用升级前数据库覆盖新聊天或发送结果。

切换失败时回退程序并保留当前数据。新版本一旦启用业务，绝不自动用旧快照覆盖聊天或发送结果。中断的切换由 transaction.json 记录，下次部署任务优先恢复；相同请求可以重复查询和执行。正常保留最近三个成功版本及对应备份，首次接入原目录另行保留。

在服务器本机调用独立控制器：

```powershell
$controller = 'C:\Apps\WeChatAgentBridge\controller'
& "$controller\runtime\python.exe" "$controller\deploy.py" status --root C:\Apps\WeChatAgentBridge
& "$controller\runtime\python.exe" "$controller\deploy.py" status --root C:\Apps\WeChatAgentBridge --request-id <run-id-attempt>
& "$controller\runtime\python.exe" "$controller\deploy.py" rollback --root C:\Apps\WeChatAgentBridge
```

`preflight --request-id ...` 验证并展开已上传包，不停止业务；`submit --request-id ... --commit ... --sha256 ...` 接收已上传的 `.zip.part` 并触发部署任务。发布目录不提供 HTTP 管理接口。详情保存在 status、task-logs 和 data/production；GitHub 日志仅输出发布状态，不上传私人数据。

## 磁盘保留与在线清理

最近三个不同成功版本、对应数据备份和上传 ZIP 继续保留。成功、已回退或被替代的其他上传包，在请求结束满 24 小时后自动清理；当前运行版本的包也受保护。请求及状态 JSON、失败请求、未知文件和 `.zip.part` 不自动删除。每次成功部署执行保留清理；异常只标记 `cleanup_pending`，不因清理失败回退正常服务。

手动检查和清理使用同一控制器，默认只预览：

```powershell
$controller = 'C:\Apps\WeChatAgentBridge\controller'
& "$controller\runtime\python.exe" -B "$controller\deploy.py" cleanup --root C:\Apps\WeChatAgentBridge
& "$controller\runtime\python.exe" -B "$controller\deploy.py" cleanup --root C:\Apps\WeChatAgentBridge --apply
```

输出包含候选文件、保护项、预计及实际删除字节。执行回执保存在 `maintenance/disk-cleanup`，记录清理前后磁盘可用空间。清理持有部署锁，发现部署事务、待处理请求或身份变化时停止；逐项核对绝对路径、重解析点、文件大小和 SHA-256，文件占用或校验失败时跳过。可以重复运行，不需要停止微信和后台，也不修改聊天库、发送状态或认证数据。

已有发布备份中的历史快照，仅在 `data` 下同一相对路径的原件存在且大小、SHA-256 相同时删除副本。删除前在该备份目录写入 `historical-snapshots.json`，记录快照相对路径、原件位置、大小和哈希；不同内容或缺失原件的快照继续保留。唯一历史快照不会因这项策略被自动删除。

恢复运行数据仍使用对应 `backups/<request-id>/data` 并检查两套 SQLite。恢复历史快照时，先读取旁边的 `historical-snapshots.json`，将安装根目录下 `source` 指向的文件核对大小和 SHA-256，再放到恢复目录的 `path` 位置。离机备份、迁移或灾难恢复包必须同时携带这份清单及其引用的历史档案，单独复制新的发布备份不包含这些历史快照。任何历史数据库恢复都只能在明确恢复操作中离线执行，不由正常程序回退自动覆盖当前数据。

## 自动就绪行为

后台每五秒自动复查就绪状态，不依赖浏览器。首次安装、程序升级、微信进程变化和迁移不要求人工发送验收或点击恢复。微信的精确指纹、内存代码、账号唯一绑定及组件完整性仍必须通过；配置不完整的会话等待配置修复，不阻塞其他会话。

普通重启在身份不变时保留水位、队列和 epoch。迁移和身份变化会废弃旧触发，并在同步后建立新基线；每个账号的迁移完成标记保存在 compatibility_state 的快照中，避免离线账号阻塞其他账号。用户主动关闭或暂停不被重置。已提交但结果不确定的发送保留 unknown 和原始尝试证据，不猜测成功、不自动重发。后台确认原生发送通道空闲且账号身份有效后，隔离该次未知回复、取消其未发送分段，自动放行后续独立消息；旧 unknown 不会跨重登永久阻塞会话。实际在途发送仍严格串行。

### 仅恢复新消息

用户明确选择不补发积压时，可在下一次部署启动前为现有 data 创建一次请求：`python -m backend.app.reply_recovery --data <现有data目录> --request-id <唯一任务标识>`。该命令只创建 `reply-recovery-request.json`，不更改在线数据库。请求有效期为 24 小时；同名已有请求不会被覆盖。

存在该请求时，部署激活等待使用完整启动窗口，让大数据库的备份及校验完成后再启动业务，避免被普通激活的 45 秒限制提前回退。

后台在部署阻挡解除、所有业务调度启动之前，先校验并备份数据库，再原子设置恢复时间、水位及处理代次，封存旧触发和未提交任务。历史、记忆、启用状态、未知发送及其尝试次数保留；延迟到达的旧消息不生成新回复。`metadata` 中的 `reply-recovery:<request-id>` 保存分界时间、备份哈希和受影响会话。重复启动只读取原回执，不移动分界；请求无效或备份失败时不启动业务。常规部署没有该请求，不会丢弃正常待处理消息。

参考：[GitHub Actions 部署](https://docs.github.com/en/actions/how-tos/deploy/configure-and-manage-deployments/control-deployments)、[Windows 交互式任务](https://learn.microsoft.com/en-us/windows/win32/taskschd/schtasks)。文件传输使用 AsyncSSH SFTP，远程控制使用原生 OpenSSH，服务生命周期由 Windows 任务承接。
