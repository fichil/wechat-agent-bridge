# 微信 Agent Bridge

把本机微信接入 AI，在网页工作台管理会话、角色、记忆和自动回复。

[下载 Windows x64 正式版](https://github.com/fichil/wechat-agent-bridge/releases/latest) · [安装与升级](docs/portable-windows.md) · [源码开发](docs/development.md)

[新版工作台与配置](docs/agent-workbench.md) · [主程序与 Vidu 独立发布](docs/automatic-deployment.md)

以下为 main 分支功能。已发布安装包请以对应版本的说明为准。

## 当前功能

- **微信会话** 汇总多个账号的聊天记录和处理进度。按账号、会话名或消息内容查找，直接切换角色、启停自动回复，或筛选待处理和已暂停的会话。
- **自动回复** 支持私聊连续消息合并、群聊精确 @ 和累计消息触发。历史补录只更新记忆。手动暂停后可选择只更新记忆、合并回复或忽略。
- **记忆与角色卡** 提供全屏编辑、查找替换、撤销重做、修改对比和草稿恢复。会话记忆能引用聊天内容并自动合并互不冲突的更新。角色卡支持 Character Card V2 导入导出和会话独立演进。
- **全局 Agent** 集中新增、测试和配置服务。选定能力、首选与多级备用后统一保存。默认文字服务为 Codex CLI，画面识别为 Vidu 插件，语音识别和合成为阿里云百炼。
- **多媒体回复** 支持按顺序发送文字、图片、原生表情和语音。发送结果不明时须先在微信核对，工作台不会自动重发。
- **运行管理** 提供调用和发送日志、离线邮件提醒、托盘启动器、数据备份迁移和程序内升级。

## 界面预览

以下截图使用模拟账号和聊天数据。

![微信会话，查看聊天记录并直接处理异常](docs/images/workbench.png)

![会话记忆，按大纲定位并引用聊天记录](docs/images/memory-editor.png)

![全局 Agent，查看服务状态和各项能力的调用顺序](docs/images/agents.png)

[查看新增 Agent 示例](docs/images/agent-create.png) · [查看手机会话界面](docs/images/workbench-mobile.png) · [查看表情库](docs/images/stickers.jpg)

## 快速开始

1. 下载正式版 ZIP，完整解压到可写目录，打开 `WeChatAgentBridge.exe`。主程序自带 Python。Codex CLI、Vidu 插件和视频用的 FFmpeg 需另行准备。
2. 在同一 Windows 用户的桌面会话登录微信，设置后台管理员账号，启动后台。本机或 SSH 私人访问使用 `http://127.0.0.1:18765`；公网 HTTPS 按安装文档配置。
3. 登录工作台，按照[配置指南](docs/agent-workbench.md)检查 Codex CLI 登录、Vidu 插件及百炼设置，创建或导入角色卡，再为需要的会话开启自动回复。

已有数据请先阅读 [升级与备份步骤](docs/portable-windows.md#升级备份与排错)，不要直接覆盖运行中的程序或 `data` 目录。

### 运行要求

Windows 10 1809 / 11 x64，或 Windows Server 2019 / 2022 / 2025 桌面环境。微信需要保持登录；关闭网页不影响后台工作，注销 Windows 用户会中断运行。

| 微信精确构建 | 账号、消息、图片与表情读取 | 文字发送 | 图片、原生表情、语音发送 |
| --- | --- | --- | --- |
| 4.2.0.53 / 4.2.0.9 | 支持 | 支持 | 支持 |
| 4.1.15.56 | 支持 | 支持 | 不支持 |

相同版本号仍需通过文件指纹和能力检查；不保证兼容其他微信构建。未知构建会暂停自动处理并显示原因。

### 数据与使用说明

聊天归档、角色和记忆保存在本地；启用 AI 时，相关消息及上下文会发送到你配置的模型服务，调用可能产生费用。API 密钥使用当前 Windows 用户的 DPAPI 加密，跨机器或用户迁移后通常需要重新填写。

原生发送组件和内置表情素材有非商业使用限制，分发时须保留许可与来源声明，详见 [许可说明](docs/portable-windows.md#许可)。

## 更多文档

- [安装、备份、迁移与升级](docs/portable-windows.md)
- [图片、表情与多条回复](docs/media-replies.md) · [角色音色与语音回复](docs/voice-replies.md)
- [源码启动与接口参考](docs/development.md) · [数据库说明](docs/database.md)
- [后台认证与 HTTPS 部署](docs/auth-and-deployment.md) · [服务器自动部署](docs/automatic-deployment.md)
