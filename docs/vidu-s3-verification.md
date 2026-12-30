# Vidu S3 对话协议验证

2026 年 12 月 30 日在 Vidu 国内站完成独立探测。**修订后的两次对话均通过三轮严格校验，最终一组 3 张合成图片的颜色和形状全部识别正确。** 一次对话需要模型自行纠正第三轮。本阶段未改动远程路由。后续整合与远程验收见[统一适配器](vidu-adapter.md)。

## 第三轮复测

脚本把每轮输出要求放到对话数据之外的独立字段，提供符合当前权限和候选素材的分段示例。模型仍须自己选择素材，按照三字段 JSON 协议返回完整记忆、回复和角色卡修改。脚本不补键、不把数组转为字符串、不在文字后追加表情。每轮需要保留先前随机代号并记住新代号。第三轮要求先返回带当前代号的文字，再单独引用指定候选表情。

对字段集合、值类型、回复格式或媒体顺序不合格的候选，脚本在原会话内最多要求模型纠正一次。纠正请求复用被拒绝前的角色和记忆，不重新创建付费会话。原有 45 秒截止时间不变。越权改卡、鉴权失败、结果超时等情况直接停止。仅在严格校验通过后才更新内存状态。

| 本次对话回执 | 第三轮观测 | 计费秒数 | 积分 |
| --- | --- | ---: | ---: |
| `baseline-fields.json` | 三个字段都是字符串，但未通过顺序检查 | 8 | 12 |
| `dialog-v2-01.json` | 加入分段示例、降低采样温度后通过 | 9 | 14 |
| `dialog-v2-02.json` | 同一版再次测试只得到文字 | 9 | 14 |
| `dialog-v3-01.json` | 增加逐轮格式约束和纠正机制后，三轮均首次通过 | 9 | 14 |
| `dialog-v3-02.json` | 第三轮首次只有文字，纠正后得到文字及正确的候选表情 | 10 | 15 |

两次最终版实测的首轮均只修改 personality，第二轮均静默补录，第三轮均保留三组代号、字段类型正确且无多余字段。首次测试没有保存原文，原始字段错误的具体原因仍未确定。复测中重现的是缺少表情，字段缺失、额外字段、非字符串值和纠正上限另有离线测试覆盖。转写事件未标出可识别的最终帧，脚本接受首个完整且通过校验的 JSON 候选，不代表已验证流式输出在所有情况下都完整。

## 图片理解

只使用 Vidu 国内站的 API 和密钥。文字测试选择 S3 内置的 qwen_omni。[Vidu 的会话参数](https://platform.vidu.cn/vidu-stream/doc/s3-avatar/realtime/steps/avatar-full-create)说明国内 doubao 支持用户视频画面，[对话控制表](https://platform.vidu.cn/vidu-stream/doc/s3-avatar/realtime/options/avatar-full-control)列出该模式的文本指令限制。因此看图单开 S3 视频会话，使用内置 doubao 和 Vidu [语音合成](https://platform.vidu.cn/docs/api-reference/audio-generation/text-to-speech)生成的同一条提问。没有使用其他模型平台的密钥。

提问为“请看现在的画面，中间是什么颜色的什么形状？只说颜色和形状。”脚本在会话创建后才决定图片顺序与颜色组合。答案仅在本地评分，提示词和音频不包含颜色、形状选项或答案。通过隔离浏览器的 RTC 发送合成图像和问题，未使用真实摄像头、麦克风、屏幕或聊天数据。未开启录播。

| 视觉回执 | 输入与结果 | 计费秒数 | 积分 |
| --- | --- | ---: | ---: |
| `vision-01.json` | 直接绘制静态图。红色正方形、绿色圆形通过。黄色三角形的 8 字回复未能解析，未留原文，结果未确认 | 25 | 38 |
| `vision-02.json` | 160 × 160 合成 PNG 经项目 normalize_image 转成 JPEG，再作为静态视频帧。红色正方形、蓝色圆形、绿色三角形全部通过 | 27 | 41 |
| `vision-prompt.json` | 一次生成语音问题，所有测试复用 | — | 10 |

最终组收到的简短原文分别为“红色，正方形。”“蓝色，圆形。”“绿色，三角形。”第二组增加首帧等待时间，记录简短的中文合成测试描述，允许对三角形给出等腰修饰。三条实测结果均无需依赖该修饰。该验证仅说明 Vidu S3 能理解这些静态图形。未验证聊天接口直接接收图片、复杂照片、文字识别或同一会话一边看图一边稳定输出三字段 JSON。

本次追加验证的 7 次实时会话均已确认 ended，合计 97 秒、148 积分，加上合成提问共 **158 积分，约 4.94 元**。不含下方首次测试的 15 积分。回执和语音样本均位于本机 `.local/vidu-s3/`，已由 Git 忽略。

## 首次测试记录

| 合成场景 | 收到首个转写事件的时间¹ | 验证结果 |
| --- | ---: | --- |
| 群聊即时回复 | 3.78 秒 | 返回包含新代号的文字和记忆，只修改合成角色卡的 personality，内存合并成功 |
| 历史消息补录 | 6.50 秒 | 保留前一轮代号并记住新代号，reply 和 role_card_update 均为空字符串 |
| 文字后接指定表情 | 11.50 秒 | 收到 238 个字符的可解析 JSON，三字段校验返回 `invalid_fields`，未进入表情顺序校验 |

¹ 从本次 WebSocket 初始化开始累计。每轮各收到一次 type 10 事件，脚本均未识别出明确的最终帧标志。前两轮结果是本次观测到的合格候选，不能据此推断生产稳定性。记忆和角色由脚本逐轮带回，未验证 Vidu 跨会话记忆。

平台确认已挂断，状态为 ended，计费 10 秒、15 积分。按[官方积分单价](https://platform.vidu.cn/vidu-stream/doc/s3-pricing)折合约 0.47 元。脚本在创建、连接和等待回复阶段共用 45 秒截止时间，实际耗时 12.89 秒，后续查账另计。只创建了一次实时会话，没有再次提交。

实测收据保存在本机 `.local/vidu-s3/session.json`。其中第三轮的 validating 表示中断时所处的步骤，最终状态和原因以顶层 not_verified、invalid_fields 为准。未保存转写原文，无法确定具体哪个字段不符。当前提示要求 memory、reply、role_card_update 均为字符串；旧版解析器还允许缺少 role_card_update，故也无法断言旧解析器一定会拒绝这次回包。实测后脚本补充了已知字段类型和额外字段计数，仅离线验证，未更改原收据。

## 首次测试覆盖范围

- 使用[已就绪的形象](https://platform.vidu.cn/vidu-stream/doc/s3-resources/image-assets/image-assets-details)和[实时版会话](https://platform.vidu.cn/vidu-stream/doc/s3-avatar/realtime/steps/avatar-full-create)，模型 vidu-s3、纯语音模式，选择 Vidu 内置的 qwen_omni 语音后端。只使用 Vidu 的模型服务和密钥。RTC 使用 Vidu 下发的临时 ARTC 凭据，未向 RTC 客户端传入 Vidu API Key。
- [对话控制](https://platform.vidu.cn/vidu-stream/doc/s3-avatar/realtime/options/avatar-full-control)使用 type 102 的 text_dialog，打开语音转写，只把 type 10 的文本作为候选。测试没有录播，RTC 只接收，未发布摄像头、麦克风或屏幕。脚本只在内存合并角色与记忆，未读写微信数据库、未发送微信消息。
- 小鲸鱼形象按项目微信群版角色卡的外观描述新绘。上传到 Vidu 的内容为单人 PNG 和测试名称，对话另用合成角色和随机代号。图片及形象回执保存在本机同一验收目录。角色形象来源与使用约定见[项目素材声明](../backend/assets/dsh-pet/NOTICE.md)和[上游项目](https://github.com/PC2005-cloud/dsh-pet)。
- 未验证看图、真实音色、图片或视频生成、原生发送、长记忆压缩、多会话隔离或断线恢复。RTC 加入成功只证明接入频道，未人工试听。尚不能用该方案替代项目完整的聊天模型。

## 复核方式

使用项目后端 Python 环境。离线测试通过模拟 HTTP 和 WebSocket 检查协议、权限、纠正次数、视觉评分、超时、挂断和防重复提交，无需密钥。

```powershell
.\.venv-backend\Scripts\python.exe -B -m unittest backend.tests.test_vidu_s3
```

独立测试配置 `.env.vidu.local` 使用 VIDU_API_KEY 和 VIDU_AVATAR_ID 两项，按每行一个名称等号值填写。它是被 Git 忽略的本地明文文件，不使用正式服务的 DPAPI 密钥库，不要提交或分享。形象检查只读访问 Vidu。RTC 预检使用前端已安装的 Playwright、Chrome 和[官方示例](https://platform.vidu.cn/vidu-stream/doc/s3-avatar/realtime/quick-start)指定的 SDK，加载前验证摘要。

```powershell
.\.venv-backend\Scripts\python.exe -B scripts\verify_vidu_s3.py --check-avatar
node scripts\vidu_s3_rtc.cjs --check
```

看图预检可追加 `--vision-question .local/vidu-s3/vision-question.mp3`。脚本固定校验该合成样本的 SHA-256，缺少样本或摘要不符时会在付费会话创建前退出。实测模式也使用同一参数选择视觉验证，省略时为文字协议验证。

只有显式使用 `--run --report <新的本地 JSON 路径>` 才会创建付费会话。脚本在提交前独占创建回执文件，不复用已有路径。创建结果未知时应先在平台核对原会话，换文件名重新运行会另行计费。挂断状态未知时，回执保留待核验的会话 ID，按[结束与查询](https://platform.vidu.cn/vidu-stream/doc/s3-avatar/realtime/steps/live-query)确认状态。
