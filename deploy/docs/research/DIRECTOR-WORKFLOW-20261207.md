# 鲲语 AI 会议主持 · 编导台真实编导工作流调研

- 日期：2026-12-07
- 范围：真实播出/现场活动中的 director、vision mixer/TD、producer、show caller、audio、graphics/playback 分工与操作法；只研究，不改仓库、不部署。
- 对象：`/root/kunyu-app/web/console.html`、`web/assets/console.js`、`web/assets/console.css` 当前 v2 编导台。
- 证据分级：
  - **[M] 厂商手册**：ATEM / vMix / TriCaster / Ross / Grass Valley。
  - **[S] 标准/机构规范**：EBU、BBC、VOA/USAGM、ITU/ISA 相关。
  - **[P] 从业者经验**：RTS 访谈、show caller、corporate AV、event production 文章。
  - **[H] 人因/HCI**：控制室ergonomics、报警管理、确认对话框研究。
  - **[I] 推断**：由以上事实推到鲲语产品，不是原文结论。
- 说明：Grass Valley、Ross 的部分 PDF 页面只能拿到手册摘录/搜索摘要，已在来源表标注“摘要核对”；报告中的直接引文只来自我实际读到的正文，摘录内容用“手册要点”表述，不冒充逐页原文。

---

## 0. 结论先行

1. **PGM 的可信度是编导台的第一属性。** 真实 switcher 的 program monitor 显示的是“实际送出”的最终画面；TriCaster 的 Look Ahead Preview 明确承诺“what you see is what you will get”。当前鲲语 PGM 多数时候是**用状态数据重建**的画面（卡片、文字、数字人帧拼出来），不是大屏真实合成结果。重建可以当“示意”，不能当“节目输出”。这是 P0。
2. **应急动作必须一条动作完成，不能弹模态确认。** VOA 的control room应急流程是“口播中断声明→fade to black→上备用全屏 graphic→通知 master control→交接”，全程没有“你确定吗”。ATEM 的 FTB 是独立按键，按下闪红，再按淡出。当前“紧急遮断/恢复直播”都走二次确认对话框，真正的 panic 场景太慢。
3. **黑场必须是独立 FTB，不是第 6 个场景。** 当前“黑场”要选场景→应用→TAKE 三步；真实播出里 FTB 是 transition 区的一键，独立于场景。P0：加独立 FTB，移除黑场 tile（或降级为“计划黑场”但不再承担应急）。
4. **“下一场景”不是预览窗口，而是工作方法。** VOA/USAGM 明确：director 和 TD 永远在 rundown 上“work ahead”；show caller 的每个 cue 都是“standby → go”两次呼叫。当前顶栏只有“当前议程/剩余”，没有“下一项/下一 cue”，不符合工作 ahead 的节奏。P1。
5. **单操作员不是“把五个人的按钮堆给一个人”。** 真实小团队会合并 director+TD、producer+show caller；corporate 单操作员还要兼 slides/chat/client/timing，注意力被切碎。鲲语应当**减少需要做的决定**（默认安全音频、预置场景、一层 overlay、固定位置），而不是增加控制。P0/P1。
6. **颜色必须一色一义。** 当前红色同时是 PGM/on-air、TAKE 主操作、PANIC 危险、REC、错误状态；正常在线又是绿色。Schneider 的 HMI 指南明确“同一颜色多义会让操作员困惑”，且“正常状态应当安静，颜色留给异常”。建议：红只给 PGM/on-air + 危险/失败；正常用中性白/灰；警告用琥珀；所有状态加文字/形状，不靠颜色单独编码。P1。
7. **状态必须三态：live / stale / unknown。** NWK 的 tally 指南有一句很重的话：“迟一秒的灯比没有灯更糟，因为操作员会信它。” 当前 `stateAt < 5500` 只判断“状态还算新”，但界面没有显示“这是几秒前的状态”；`staleFrame` 只在数字人说话时检查。P0/P1。
8. **AI 播报必须先预览再上屏。** 真实 producer 对内容负责，director 对技术负责；VOA 说“No surprises”。当前“智能回答”可以直接生成并朗读，语音识别还有“自动播报”开关。对 AI 主持，这是把未经审核的内容直接送上大屏。P0。
9. **不可逆的非应急动作要有确认或撤销，应急动作反而不要确认。** NN/g：确认框滥用会训练用户“看都不看就点 Yes”；MIT 的 UI 课直接说“可逆/undo 通常比 confirmation 更好”。当前“清空字幕”“停止录制”是一键无回头，而 PANIC/RECOVER 却要确认，优先级正好相反。P1。
10. **不要在 PGM 上做全屏闪白/呼吸动画。** 真实 tally 是稳定红灯；Schneider 说动画只应为“把注意力拉到异常”而存在。当前 TAKE 会在 program viewport 上闪 760ms，可能正好遮住一个坏切。P1/P2。
11. **Shift+Enter 作为 TAKE 是合理的 Web 折中，但只能是辅助。** TriCaster 的 Take 是 Enter、Auto 是 Spacebar；ATEM 是物理 TAKE/AUTO/CUT；vMix 可自定义任意键。Shift+Enter 避免了输入框冲突、降低了误触，但在高压下不如一个固定的大按钮/硬件键。保留，但主入口必须是屏幕上的 TAKE，且只在“PVW 已确认、舞台在线、与 PGM 不同”时点亮。P1/P2。
12. **电视台的“能力”不是编导台的“需求”。** 30 路输入、多 bank、M/E、MiniME、多 DSK、T-bar、PREV TRANS、wipe/DVE/stinger、每路音频 mixer，对 6 场景单人是认知税。该抄的是 PGM/PVW、look-ahead、FTB、tally、rundown、一层 DSK、AFV、Express 式简化，而不是它的规模。P1。

---

## 1. 真实角色：谁做什么，单人时怎么合并

### 1.1 传统电视 gallery 的分工

| 角色 | 真实职责（手册/机构原文要点） | 关键产出 | 证据 |
|---|---|---|---|
| **Director** | 与 producer 定节目形态；设计机位/布光/声音/布景；与 PA、producer 做 running order 和 call sheet；**排练时指导 vision mixer，直播时领导他**；跟脚本和 running order；**决定下一个镜头、VT、graphic 或其他 source**；在切之前 warning 摄像/图形；cue presenter；running order 变化要通知全组；对演播室技术面负责 | 决策“下一镜是什么”、对 VM 下指令、对全组负责 | [S9] |
| **Producer** | 对节目**内容**负责；与 director 一起定“look”；对节目内容顺序有编辑权；技术问题通常由 director 覆盖；与 presenter 沟通；与 PA 讨论时长并调整 | 内容、编辑顺序、时长取舍 | [S9] |
| **PA / Production Assistant（英式）** | 按节目时长工作；测试 presenter comms；按 running order 掌握每条 VT/read/title 的时长；跟踪 under/over run；给 studio 倒计时（2m/1m/30s/20s/10-0）；给 director VT/graphic 的 timing | 计时、倒计时、running order 执行 | [S9] |
| **Floor Manager** | director 在地面的代表；听 director talkback；对演播室地面安全负责；用大声清晰的口令和手信号给 on-air/off-air/时长；3/2/1 只用手信号 | 地面执行、talent cue、安全 | [S9] |
| **Vision Mixer / TD** | 操作 switcher；按 director 指令做 live cut/transition/DVE；跟脚本和 monitor；在压力下保持“外行看不出慌” | 实际 PGM 切换、transition、key | [S9][S10] |
| **Technical Director（EBU 定义）** | 在 PCR 对 operations 负总责；保证 PCR 设备正常；通过 CCU 匹配摄像机；监督其他 PCR crew；协调全组并处理技术问题 | 技术系统与 crew 协调 | [S11] |
| **Audio** | 混音、话筒、AFV、mute；corporate 场景中 mic 故障时“换 tested spare”，TD 继续看节目 | 节目声音、话筒切换 | [S9][S28] |
| **Graphics** | 按 director/cue 出 lower third、full-screen、动画；DSK/keyer | 图文层 | [S9][S6] |
| **Playback / EVS** | VT/package 的 cue、roll、回放；standby 后由 director 喊 roll | 素材播放 | [S9][S14] |

补充：BBC 的演播室把 **Technical Manager、Vision Mixer、Director、Production Assistant** 四个控制位放在同一 PCR，并刻意让 desk/monitor stack 保持 **direct line-of-sight**；这说明“谁看谁、谁对谁说话”是布局的第一约束，不是装饰。[S12]

### 1.2 小团队/单人时哪些职责合并

- **Director + TD/VM 合并**是最常见的单人模式：一个人既决定下一镜，又实际按 TAKE。招聘文本直接把“TD-Director”作为一个岗位；新闻台小市场也常见 director 兼 TD。[S14 相关岗位摘要；I]
- **Producer + Show Caller 合并**：show caller 文章明确说，“On a small show, the caller might be the same person building the rundown and running the board.” [S25]
- **Stage Manager + Show Caller + TD + Producer 合并**：corporate production manager 的岗位描述直接写 “Act as a Stage Manager, Show Caller, Technical Director, and Show Producer as required” [S32]。
- **企业活动单操作员还要兼 slides/chat/client/timing**：从业者文章说，stream manager 可能同时管 slides、chat、客户问题、时钟，“Each of those things pulls attention away from the broadcast itself.” [S30]
- **Heuvelman** 也强调 show caller/director/technical producer 的“exact division of responsibilities can vary between productions”，小制作会合并，但**职责仍要有人明确覆盖**。[S27]

### 1.3 映射到鲲语编导台

| 真实角色 | 鲲语当前对应 | 差距 |
|---|---|---|
| Director（决定下一场景/下一 cue） | 场景 tile + TAKE + 顶栏议程 | 没有“下一项/下一 cue”常驻；没有 cue sheet |
| TD/VM（实际切换、transition、key） | TAKE、PGM/PVW、lower-third 场景 | 没有真实 PGM feed；没有独立 FTB；没有独立 DSK 开关 |
| Producer（内容/顺序） | 场景文案、数字人播报、会议议程 | AI 回答可直接上屏；没有“生成→审核→播报” |
| Show caller（standby/go、计时） | 顶栏“当前议程/剩余” | 没有 standby 状态、下一项、hard out |
| Audio（电平、mic、AFV） | 右侧“现场声音 静音” | 没有节目电平表、没有 per-scene AFV |
| Graphics（lower third/full-screen） | 6 个 scene card | lower third 不能独立开关/叠加 |
| Playback（VT/EVS） | 上传音频、固定缓存 | 没有 cue 列表/roll 状态 |
| Floor manager（talent cue） | 无 | 数字人不需要地面 cue，但大屏/舞台需要状态回传 |

**结论**：鲲语的单人实际上承担了 **director + TD + show caller + graphics + playback + audio mute** 六件事；这不是“把六个面板都做出来”，而是“把六件事的默认值做好”。凡是能预置的（场景音频、字幕、大屏、过渡）都应预置；凡是需要判断的（下一场景、是否上屏、是否应急）才留给操作员。

---

## 2. 真实操作顺序：从 rundown 到 TAKE

### 2.1 开播前

真实顺序不是“打开 switcher 就开始切”，而是：

1. **Rundown 锁定**：rundown 是“施工蓝图”，不是大概的议程；缺信息就会在直播中变成无法修的基础缺陷。[S14]
2. **Tech check / rehearsal**：Surrey 的 director “Rehearses the studio before the show and decides on camera position and framing with the camera team”；排练时 director 已经在指导 VM。[S9]
3. **“No surprises”**：VOA 说任何不寻常元素（乐器、演示、表演者）都要提前 3 天通知，以便准备 studio/crew/equipment；“No surprises” is an old and wise TV saying。[S14]
4. **Graphics/audio/backup 检查**：VOA 要求 line producer 在 air 前核对 graphics 与 rundown 编号；video element 要有 “Black Magic” backup；evergreen 备播节目要准备好。[S14]
5. **Corporations**：run of show 要锁到 48–72 小时/一周前，full technical rehearsal；buffer 放在 speaker handoff、video roll-in、award walk-up，而不是平均撒。[S29/S33 摘要；P]

从业者一句话总结：**“the preparation is the production”**——彩排不是可选项，彩排就是制作本身；cut rehearsal 等于把失败推到 live。[S30]

### 2.2 直播中的标准顺序

1. **Director 决定 next source**（镜头/VT/graphic/场景）。
2. **Show caller / director 喊 “Standby, [cue]”**：给部门时间确认 ready；不能把 standby 和 go 合成一句。[S25]
3. **TD/VM 把 next source 放上 PVW**；PVW 只显示“下一刀会送出什么”，不碰 PGM。[S1][S6]
4. **Ready 确认**：show caller 要求部门回 “standing by/ready”；**“Silence on comms is not confirmation.”** [S25]
5. **Director 喊 “Take”/“Cue X, go”**；TD 按 CUT/AUTO；PGM 立即/按 rate 变化；tally 变红。[S1][S6][S25]
6. **Post-take**：PVW 自动变成旧 PGM（flip-flop）；TD 立即准备下一项；audio/graphics 按 cue 跟进。[S16]
7. **记录**：rundown 上记 actual；出问题记 post-mortem，live 中不纠缠。[S14]

**关键纪律**：VOA 明确“Except for the Director, no one in the control room uses the words ROLL, TRACK, TAKE KEY or ANIMATE.” 并且“Crew should hear only one voice throughout the program.” [S14] 这对鲲语的含义是：**一个操作员只能有一个“当前指令源”**；UI 不能同时让 speech 面板、scene 面板、meeting 面板都像“主控制”。

### 2.3 PGM/PVW/TAKE/transition/T-bar/FTB/DSK/AFV/tally 的真实语义

| 操作 | 真实行为（手册） | 对鲲语的含义 |
|---|---|---|
| **PGM（Program）** | 正在送出/录制/播出的主输出；ATEM program bus 按钮红色；hot switch 可直接换 background。[S1] | PGM 必须是“观众看到的最终画面”，不是“服务器意图” |
| **PVW（Preview）** | 下一刀要送出的 source；ATEM preview bus 绿色；下一次 transition 时送到 program。[S1] | PVW 是“已确认的下一场景”，不是草稿；草稿不能 TAKE |
| **TAKE / CUT** | vMix：Cut “instantly swaps the Preview Window with the Output Window”；ATEM：CUT 立即切 PGM/PVW，不管当前 transition 类型。[S3][S2 摘要] | TAKE 是原子动作；不要“先淡出再淡入”造成中间态 |
| **AUTO / transition** | ATEM：AUTO 按 rate 执行所选 transition；vMix：四个自定义 transition 按钮；TriCaster：Take 是直切，Auto 按 delegated layers 的 transition 执行。[S1][S3][S6] | 6 个静态场景只需 cut/fade；不要 wipe/DVE/stinger |
| **T-bar / fader** | vMix：Fade Bar/T-Bar 手动在 Preview 和 Output 之间过渡，效果取第一个 transition 按钮；TriCaster：拖到一半会产生 partial transition，可用于分屏。[S3][S6] | 单人不需要 partial transition；partial 状态是事故温床 |
| **FTB（Fade to Black）** | ATEM：把**整个 program video output** 淡到黑；闪红直到再按；再按以同 rate 淡回；**FTB 不能被 preview**。[S1] vMix：FTB 影响 recordings/external/fullscreen，但**不影响 Output window**，方便 operator 继续排下一个 source。[S3] TriCaster：FTB 是“final overlay layer”，盖住所有层；按钮在操作中 pulsing；显示/隐藏 FTB 会触发 Autoplay/AFV，并把 Master Audio 淡到 mute。[S6] | 黑场是独立、锁存、可一键恢复的“总闸”，不是普通场景 |
| **DSK / keyer** | ATEM：DSK ON AIR 直接 cut on/off；AUTO 按 rate mix；TIE 把 DSK 绑到下一次 transition。[S1] TriCaster：DSK 层在 BKGD 之上，可有多层。[S6] | lower third 应是“叠在数字人上的一层”，不是“换成一张全屏卡” |
| **AFV（audio follow video）** | vMix：FTB 可选 “Fade To Black includes Audio”；TriCaster：Follow Program Video 让音频只在对应视频上 PGM 时才出声，否则从 mix 移除，VU 表变灰。[S3][S6] | 场景切换应带音频策略；否则观众会听到“画面是待机、声音还在讲” |
| **Tally** | 红=PGM（观众看到的），绿=PVW（下一刀）；multiview 用边框、面板用灯；摄像师红时保持构图，绿时准备。[S15] | 我们对数字人没有摄像师，但 PGM/PVW 边框、source badge、stage health 就是 tally |
| **Transition Preview / PREV TRANS** | ATEM：PREV TRANS 让 transition 只在 preview 输出上跑一遍，preview 与 program 一致，“confirm you are going to get what you want”；**FTB 不能 preview**。[S1] Ross：可在 preview 输出预览 transition；independent key-only/MiniME 不能 preview。[S7 摘要] GV：Trans PVW 只在 LAP 输出上执行，完成自动取消。[S8 摘要] | 静态场景不需要“预演过渡”；如果做 overlay fade，才需要 limited PREV TRANS |
| **Rundown / hard out** | Avid：Hard Out Clock 显示到下一个手动 set time 的时间；Over/Under 显示超时/欠时；超时数字变红。[S34] | 顶栏“剩余”应升级为“当前项剩余 + 下一项 + hard out” |
| **Rehearsal** | Surrey：排练时 director 指导 VM；corporate：full technical rehearsal，speaker 走台、找 confidence monitor/timer。[S9][S33] | 预检不等于彩排；需要“彩排模式”或至少 TTS/LLM 预演 |

### 2.4 真实“rundown”与企业议程的差别

Baltimore AV 的定义很干脆：**“An agenda is a list of time blocks. A run of show is a list of state changes.”** 一个“9:00–9:15 opening remarks”在 run of show 里会拆成五条 cue：walk-in music 淡出、灯光变 stage look、标题 slide 变 speaker slide、speaker mic live、confidence timer 15 分钟。[S29]

企业活动的 cue key 通常是 **LX 灯光 / VID 视频 / SND 声音 / GFX 幻灯片与图形 / SM 舞台监督**；每一行要有一个 owner，“Give every row one owner; shared ownership means nobody calls it.” [S33]

对鲲语的含义：会议议程只是“time blocks”；编导台需要的是**每个议程项对应的 scene/audio/caption/大屏状态变化**，以及“下一项”的 standby。当前“会议”tab 只显示状态/当前议程/剩余，不够。

---

## 3. “下一场景”怎么准备，什么时候不能 TAKE

### 3.1 准备下一场景的标准动作

1. **在当前节目还在播时，就把下一 source 放上 PVW**——这就是 work ahead。[S14]
2. **检查 PVW 的最终合成**，不是只看“source 选对了”。TriCaster 的 Look Ahead Preview 显示的是“对当前所有 delegated layers 执行 Take 后的结果”，包括 DSK 的 on/off 状态；所以“what you see is what you will get”。[S6]
3. **确认 audio/caption/大屏状态**：TriCaster 的 Preview 会根据 delegated layers 显示 DSK 在 Take 后是上还是下；AFV 让音频跟视频。[S6]
4. **给 cue 两次呼叫**：standby → ready → go；不能把两次合成一次。[S25]
5. **Take 后立即准备下一项**：Eyevinn 的软件 switcher 指南说 Take **原子交换** PVW/PGM，旧 PGM 自动变新 PVW，“never any dead air or in-between state”；操作员可以在 take 进行中改 PVW，下一次 Take 用按下瞬间的 PVW。[S16]

### 3.2 什么时候不能 TAKE

| 条件 | 为什么不能 TAKE | 真实依据 | 鲲语当前 |
|---|---|---|---|
| PVW 没有“已确认”的下一场景 | 没有可送出的 source | [S1][S6] | TAKE disabled；正确 |
| 只有草稿，未“应用到预览” | 草稿不是已确认的承诺 | TriCaster Preview 只显示已 delegate 的 next state；[S6] | TAKE disabled；正确 |
| PVW 与 PGM 相同 | 空切，无意义，可能造成假确认 | [S16] Take 是 swap；相同 source 没有变化 | TAKE disabled；正确 |
| 舞台离线 / `applied_revision` 未追上 | 服务器意图不等于已上屏 | [S16] 原子 swap 的前提是两端都在 | 显示“等待舞台确认”；正确 |
| 控制权不在本机 | 别人可能正在操作 | [S9] 一个 director 一个指令源 | 只读；正确 |
| 预检 NO-GO 且尚未开播 | 系统未准备好 | [S30] preparation is production | 只提示，不硬阻断；建议区分“未开播”与“已直播” |
| FTB/black 正在生效 | 黑场中 TAKE 语义不同；应先明确退出 black | [S1] FTB 是独立锁存状态 | PANIC 时 TAKE 禁用；需定义“TAKE 是否自动取消 FTB” |
| transition 不能 preview（FTB、key-only、MiniME） | 不能假装 PVW 已经验证过 | [S1][S7] | 没有 FTB/PREV TRANS，暂无此问题；加 FTB 后必须明确 |
| 音频/字幕/大屏未就绪 | 画面切了但声音/字幕不匹配 | [S3][S6] AFV/DSK 是合成的一部分 | 目前 PVW 只显示画面，不显示音频/字幕状态 |
| 内容未审核（AI 回答/嘉宾名） | 上屏内容可能错 | [S9] producer 对内容负责；[S14] no surprises | chat 可直接播；P0 风险 |

### 3.3 Take 的原子性与“回切”

- **原子 swap**：Eyevinn 明确 “Pressing Take swaps PVW ↔ PGM atomically.” 并且 “The previous PGM source automatically becomes the new PVW — never any dead air or in-between state.” [S16]
- **旧 PGM 变新 PVW** 是肌肉记忆的基础：切完 name card，PVW 自动回到 avatar live，下一次 TAKE 就回数字人。当前鲲语把“回切”做成单独的 rollback 按钮，方向是对的，但多了一步；建议 TAKE 后自动 flip-flop，并保留 rollback 作为历史栈。
- **Auto 可以中途 hold/abort**：Ross 手册要点：auto transition 中再按 Auto 会 hold 在当前位，按 Cut 会 abort 并回原 source。[S7 摘要] 这提醒我们：**任何“部分完成”的 transition 都需要明确的 hold/abort 语义**；鲲语用 cut，没有这个问题，也不应该引入 T-bar。
- **FTB 与 TAKE 的关系**：Eyevinn 的软件 switcher 规定 “A take while FTB is active automatically cancels the FTB.” [S16] 真实 ATEM 的 FTB 是独立锁存，再按才淡回；两者不同。鲲语应明确：PANIC 是锁存安全态，TAKE 不能绕过；FTB 是可视黑场，TAKE 是否取消要写清楚，不能靠猜。

---

## 4. 出错/事故：标准动作与确认策略

### 4.1 VOA 的 control room 应急顺序（最接近“标准答案”）

VOA Best Practices Guide 的 Appendix 给出 TV control room 的紧急撤离动作：

1. Director 要 Producer 让 anchor 说：“We must interrupt this program, please stand by. We will return as soon as possible.”
2. **Director 或 TD 把 anchor fade to black，并 fade up 到通用 VOA full-screen graphic。**
3. Director/TD 通知 TVMC：ID graphic 已上，control room/studio 人员正在撤离。
4. **TVMC 用同一张 graphic 无缝接管路径**，然后撤离。
5. 实现要求：每个 control room switcher 和 Master Control 都预装这张 full-screen graphic；Broadcast Operations 负责日常保持。[S13]

这条流程的关键不是“黑场”，而是**“黑场→备用卡→通知→交接”**。黑场只是过渡，不是终点；备用卡必须是预置的、可一键上的、和品牌一致的。鲲语的 PANIC 做的是“安全待机+静音+隐藏字幕”，相当于“备用卡”，方向对；但入口和确认方式不对。

### 4.2 通用事故处理顺序

| 阶段 | 标准动作 | 证据/说明 |
|---|---|---|
| **Detect** | 先确认是 source 故障、链路故障还是内容错误；看 tally/PGM，不看“绿色状态” | [S15][S21] |
| **Contain** | 先切断错误内容：FTB / 备用卡 / mute；不要试图在 live 上修 | [S13][S28] |
| **Fallback** | 切到预置 backup：品牌待机、应急卡、固定缓存、黑场 | [S14] backup video elements/evergreen show |
| **Notify** | 用一句话说明“什么坏了、谁在处理、预计多久”；corporate TD 的 intercom 口径是 “name the fault, assign the department, confirm recovery, and move on.” [S28] | 鲲语可用 banner + 命令记录，不需要语音 |
| **Recover** | 恢复前先确认 source 真的可用；fade up，恢复 audio/caption；确认 PGM 与实际一致 | [S13] |
| **Post-mortem** | live 中不纠缠；“DON'T DWELL ON A PROBLEM THAT IS NOT INSTANTLY FIXABLE. MOVE ON TO THE NEXT ELEMENT.” [S14] | 事后看 audit log |

### 4.3 PANIC / FTB / 黑场 / freeze / reconnect 的区别

| 动作 | 真实语义 | 是否锁存 | 音频 | 适用 |
|---|---|---|---|---|
| **FTB** | 整个 program video 淡到黑；再按淡回 | 是（ATEM 闪红直到再按） | 可选 AFV；vMix 可设 “FTB includes audio” | 计划黑场、事故遮挡、换景 |
| **PANIC / safety** | 切安全卡 + mute + hide captions | 是（直到 RECOVER） | mute | 内容/声音事故、不可控发言 |
| **Black scene** | 普通场景切换，进 PGM 后可以再 TAKE 别的 | 否 | 取决于场景策略 | 计划内的黑场画面 |
| **Freeze** | 冻住最后一帧，避免黑屏 | 是 | 不变 | 短暂链路抖动；但“冻住一张人脸”通常比切卡更糟 |
| **Reconnect** | 重连 source，不自动上屏 | 否 | 不变 | 数字人渲染/网络短断 |
| **Failover** | 自动/手动切 backup chain | 取决于系统 | 取决于系统 | 服务器/链路故障；自动 failover 必须可见、可解释 |

**建议**：鲲语保留 PANIC（安全卡+静音+字幕关）作为“内容/声音事故”的总闸；新增 FTB 作为“画面黑场”的独立总闸；黑场 tile 从场景网格移除，避免两个黑场语义。freeze 不做自动；数字人帧停滞时显示“停滞 Ns”并给一键“切安全画面”，不自动切。

### 4.4 哪些必须一键，哪些必须二次确认

先看真实世界：
- **应急是一键/按住**：VOA 的 fade to black + graphic 没有确认框；Eventide 的 PANIC/DUMP 是专门按键，DUMP 按住会 erase/mute 直到松开，手册称其为 “panic button function for use if all hell breaks loose”。[S35 摘要]
- **不可逆/影响他人要确认**：NN/g 说 confirmation 只应用于“serious consequences / cannot be undone”；滥用会训练用户盲点 Yes。[S23]
- **可逆优先 undo**：MIT 6.831 的结论是“In general, reversibility (i.e. undo) is a far better solution than confirmation.” [S24 摘要]

| 动作 | 建议 | 理由 |
|---|---|---|
| **TAKE** | **一键，无确认**；只在 PVW 已确认/舞台在线/与 PGM 不同时可用 | 真实 switcher 的 TAKE 就是即时；确认会破坏节奏；有 rollback/flip-flop 可逆 |
| **Rollback / flip-flop** | 一键，无确认 | 可逆；真实 take 后旧 PGM 自动变 PVW |
| **FTB** | **一键，无确认**；按下锁存，再按淡回 | 真实 FTB 是独立键；黑场必须比对话框快 |
| **PANIC** | **按住 300–500ms，无模态**；锁存到 RECOVER | 防误触 + 应急速度；Eventide 的 hold 设计可借鉴 |
| **RECOVER** | 一键，无确认 | 恢复越快越好；有 fade up/确认状态 |
| **Mute** | 一键，无确认 | 可逆、即时 |
| **Captions on/off** | 一键，无确认 | 可逆 |
| **Clear captions** | 确认 **或** 10s undo toast | 不可逆；但如果是“清掉错误字幕”的应急，undo 比确认更合适 |
| **Stop recording** | 确认 | 结束文件，不可逆；且不是秒级应急 |
| **Enter/Exit bigscreen** | 进入需确认/按住；退出可一键 | 观众可见，误触成本高；退出是恢复 |
| **Takeover（他人控制中）** | 二次确认 + expected_lease_id | 影响另一个操作员；当前已做对 |
| **Release control** | 二次确认 | 影响控制权；当前已做对 |
| **End meeting / delete KB / change voice** | 二次确认 + 权限 | 不可逆/影响全场 |
| **AI speech send** | 先预览，再“发送”；发送可一键，但必须已预览 | 内容是不可逆的“上屏”；不是靠确认框，而是靠 preview 队列 |
| **Voice auto-send** | 默认关闭/移除 | 识别错误会直接上屏；这是“自动切播”的语音版 |

---

## 5. 单操作员的眼-手线：什么常驻，什么收进 tab

### 5.1 人因证据

- Winsted 的控制室人因指南：操作员注意力应聚焦在“single source of vital information relevant to each situation”；主画面应落在 **30° viewing cone**；大屏观看距离为图像高度的 **2×–6×**；触摸屏应在工作台边缘 **<28"**，以便放松坐姿可触；高压下操作员用鼠标找图标/点击会更困难，触摸/大目标更容易。[S19]
- Takeone 的控制室规划：**director 通常坐中间，TD 紧邻 director 操作 switcher，audio 在侧面，graphics/replay 在附近**；3–5 人的小团队适合 linear layout，6–12 人适合 horseshoe。[S18]
- BBC 的 PCR 四个控制位（Technical Manager、Vision Mixer、Director、PA）保持 direct line-of-sight。[S12]
- 对鲲语：单人坐在中间，PGM 是“single source of vital information”，PVW 是次级但必须同屏；TAKE/FTB/PANIC 在右手/键盘可达范围；tab 只放“可延后阅读”的信息。

### 5.2 当前布局审计

| 区域 | 当前 | 评价 |
|---|---|---|
| 顶栏 | 舞台在线、预检、时钟、打开舞台、设置 | 好：状态与入口集中；缺“下一项/hard out” |
| 控制权条 | 只读/本机/他人 + 接管/交还 | 好：单写者、可解释；缺租约到期倒计时 |
| PGM/PVW 墙 | 等大 16:9，PGM 红、PVW 中性 | 好：常暗、标签清楚；PGM 不够“主”、PVW 缺音频/字幕摘要 |
| 场景选择 | 6 tile，固定位置，PVW/PGM badge | 好：固定位置=肌肉记忆；黑场不该在这里 |
| 切播条 | 回切 + TAKE（Shift+Enter） | 好：动作集中；缺 FTB/PANIC/RECOVER |
| 现场信息 tabs | 字幕/预检/命令/会议 | 合理：日志类可 tab；但“字幕最后一行/音频表/REC”不应只在 tab |
| 右侧现场控制 | 画面/声音/字幕/大屏/录制 | 好：信号链顺序；但“安全控制”在它下面，太远 |
| 安全控制 | PANIC/RECOVER，均确认 | 位置偏、确认慢；应移到切播条 |
| 数字人播报 | 大 textarea + 发送/打断/语音 | 高频但高风险；缺预览队列；voiceAutoSend 危险 |

### 5.3 建议的常驻/收起分层

| 信息/动作 | 常驻 | 可收进 tab/折叠 | 理由 |
|---|---|---|---|
| PGM 实际画面 + PGM 标签 + 帧龄 | ✅ | | 唯一“观众看到什么”的真相 |
| PVW 已确认画面 + “将带什么音频/字幕” | ✅ | | 下一刀承诺 |
| 当前议程 + 当前项剩余 + 下一项 + hard out | ✅ | | work ahead / backtime |
| TAKE / Rollback / FTB / PANIC / RECOVER | ✅ | | 眼-手线，必须在同一区 |
| 主音频 mute + 电平表 + AFV 状态 | ✅ | | 声音事故比画面事故更常见 |
| 字幕 on/off + 最后一行 | ✅ | 完整 feed | 观众看到字幕；最后一行是 confidence |
| REC 状态 + 已录时长 | ✅ | 下载/删除 | 录制是交付物 |
| 舞台在线/帧龄/lease | ✅ | | 状态可信度 |
| 预检 GO/NO-GO 摘要 | ✅ | 详细 checks | 开播前需要，直播中只需摘要 |
| 命令记录/延迟 | | ✅ | 事后审计，不占眼位 |
| 会议详情/纪要 | | ✅ | 议程已在顶栏 |
| 维护（重连/清字幕/下载） | | ✅ | 低频 |
| 数字人播报完整编辑 | 可常驻但收起 | ✅ | 高频发送，但不应挤压安全区 |

### 5.4 建议布局（ASCII）

```
┌──────────────────────────────────────────────────────────────┐
│ 品牌 | 舞台在线/帧龄 | 预检 GO/NO-GO | 当前议程 剩余 | 下一项 | 时钟 │
│ 控制权：本机控制中 / 他人控制 / 只读 | 编导名 | 接管/交还          │
├───────────────────────────────────────────────┬──────────────┤
│  PGM（大，真实节目输出，红边，帧龄）           │ 信号链        │
│  ┌───────────────────────────────┐            │ 数字人  ●     │
│  │                               │  PVW（小）  │ 声音    ●     │
│  │       actual program          │  ┌───────┐  │ 字幕    ●     │
│  │                               │  │ next  │  │ 大屏    ●     │
│  └───────────────────────────────┘  └───────┘  │ 录制    ●     │
│  场景：数字人 | 待机 | 问题卡 | 名牌 | 应急      │ 维护（折叠）   │
│  overlay：名牌 ON AIR / 字幕 ON AIR             │              │
├───────────────────────────────────────────────┤ 播报（可折叠）  │
│  FTB │ 回切 │      TAKE (Shift+Enter) │ PANIC  │ 预览→发送      │
├───────────────────────────────────────────────┴──────────────┤
│ 常驻微状态：音频表 | 字幕最后一行 | REC 00:12:34 | 舞台 1.2s 前   │
├──────────────────────────────────────────────────────────────┤
│ tabs：完整字幕 | 预检 | 命令记录 | 会议                          │
└──────────────────────────────────────────────────────────────┘
```

---

## 6. 键盘/硬件/肌肉记忆

### 6.1 真实面板的做法

- **ATEM 硬件面板**：source select 行、PROGRAM 行、PREV TRANS 行固定排列；一个 source 一个按钮；Program 红、Preview 绿；shift 用闪烁表示。[S1][S2]
- **防误触的经典设计**：ATEM 官方手册明确，preview/select/transition 按钮支持 double-press 作为 shift 快捷，但 **“Double-pressing is not implemented for the program bus as it would cause the program output to momentarily show the wrong source.”** [S2 摘要] 这句话是“不要在 PGM 上做快捷手势”的最好证据。
- **Ross Carbonite**：Bus Map 让每个按钮对应固定 source；Shift 可设 toggle/momentary，保证“确定、可重复”的按键序列。[S7 摘要]
- **vMix**：支持任意键盘/MIDI/X-Keys/Stream Deck；Stream Deck 按钮可显示 live thumbnail，约 4 次/秒更新。[S3]
- **TriCaster**：Take 的键盘快捷键是 **Enter**，Auto 是 **Spacebar**；Take 直切所有 delegated layers。[S6]
- **ATEM**：CUT 立即切 PGM/PVW，不管 transition 类型。[S2 摘要]

### 6.2 Shift+Enter 评估

| 维度 | 评估 |
|---|---|
| 优点 | 避开 textarea/input 的回车；组合键降低误触；`aria-keyshortcuts`/kbd 提示可发现；当前实现有 focus 保护 |
| 缺点 | 不是行业标准（TriCaster=Enter，ATEM=物理键）；高压下两键组合比单键慢；Shift+Enter 在文本框里是换行，肌肉记忆冲突；无 PANIC/FTB 快捷键 |
| 结论 | **保留为辅助快捷键**，但主操作必须是屏幕上的大 TAKE；增加可选 `F9`/硬件键映射；PANIC 用按住，不用组合键 |

**建议键位**（仅在焦点不在输入框/对话框时生效）：
- `Shift+Enter` = TAKE（保留）
- `F9` = TAKE（可选，单键）
- `B` = FTB（需确认焦点不在输入框；或 `Ctrl+B`）
- `Escape` 长按 500ms = PANIC？不建议（Escape 还用于关对话框）；用 `F12` 或 `Ctrl+Shift+P` 更安全
- `M` = mute（焦点保护）
- `L` = lower third ON AIR toggle（焦点保护）
- `R` = rollback（焦点保护）
- 所有单字母键都要有“输入框/对话框聚焦时不触发”的硬保护；更稳妥是只用 F 键/组合键。

### 6.3 防误触原则

1. **固定位置，不拖拽、不重排**：6 个 tile 的顺序按使用频率，不按严重度；黑场从 tile 移除。
2. **动作分级**：高频可逆（TAKE/rollback/mute）大按钮；低频不可逆（clear/stop rec）收进维护/确认；应急（FTB/PANIC）独立、带形状/护栏。
3. **不把 PGM 当快捷目标**：PGM 只读，不允许点击 PGM 直接换 source（当前已做对）。
4. **状态门控**：TAKE 只在“PVW 已确认、PGM≠PVW、舞台在线、控制权在本机”时亮；未满足时按钮上直接写原因（“草稿未应用”“舞台未确认”“同一画面”），不要只灰掉。
5. **一次动作一个结果**：不要“点一下同时切画面+改音频+开字幕+动大屏”而 UI 不预告；如果做 AFV，PVW 必须写“将静音/将开字幕”。

---

## 7. 编导最讨厌/最不信任的 UI 行为

| # | 行为 | 为什么讨厌 | 证据 | 当前鲲语 | 建议 |
|---|---|---|---|---|---|
| 1 | **迟到/过期状态** | 操作员会信灯；迟一秒比没有更糟 | NWK: “A light that arrives one second late is worse than no light, because the operator trusts it.” [S15] | 1.5s 轮询；有 `stateAt` 但 UI 不显示“几秒前” | 所有关键状态加 “N s 前”；超过阈值变灰/琥珀；TAKE 禁用 |
| 2 | **假在线/假绿** | 绿只证明“代码路径没报错”，不证明画面真的在 | Azimuth: “Grey is not green.” “If the answer is not 'just now', it should not be green.” [S21]；PureTensor: “A monitoring control that cannot fail is indistinguishable from a monitoring control that is working.” [S22] | `stageOnline()` + `staleFrame` 只在 speaking 时查；正常状态用绿色 | 三态 live/stale/unknown；正常状态改中性白/灰；帧龄常显 |
| 3 | **颜色多义** | 红=PGM/危险/主操作/REC/错误，绿=正常，观众和操作员都难分辨 | Schneider: “If the same color has multiple meanings then the operator will often become confused...” [S20] | 红贯穿 PGM、TAKE、PANIC、错误、REC；绿=ok | 红只给 PGM/on-air + 危险/失败；正常中性；警告琥珀；加文字/形状 |
| 4 | **正常状态也在动** | 呼吸/脉冲/闪白会持续抢注意力，掩盖异常 | Schneider: 动画应“with the deliberate intent of drawing the operator's attention” [S20] | PGM tally breathe 2.8s；online dot pulse；TAKE 全屏闪 760ms | PGM 稳定红；正常不闪；只有异常/transition 才动 |
| 5 | **隐藏的确认/确认疲劳** | 弹窗多了就盲点 Yes；应急时弹窗最致命 | NN/g: “if you warn people too much, they stop paying attention.” [S23]；MIT: undo 优于 confirmation [S24] | PANIC/RECOVER 弹窗；clear captions 无确认 | 应急一键/按住；不可逆用 confirm/undo；确认文案要具体 |
| 6 | **不可逆操作没有回头** | 误点清字幕/停录制无法恢复 | NN/g 8 guidelines；MIT undo [S23][S24] | 清字幕一键；停录制一键 | 清字幕 undo toast；停录制确认；重要操作写审计 |
| 7 | **自动切播/自动上屏** | 操作员失去“我按了才发生”的因果感 | VOA “No surprises” [S14]；单人注意力被切碎 [S30] | `voiceAutoSend` 可自动播报；chat 可直接朗读 | 默认关闭/移除；AI 回答先生成预览；任何自动只做“建议”不做“上屏” |
| 8 | **模态对话框打断直播** | 直播中弹窗会遮住 PGM/抢焦点 | RTS: “you don't get a second chance” [S10]；NN/g [S23] | 交接/安全/确认都是 modal | 直播中禁止模态；应急用按住；非应急在侧栏 |
| 9 | **关键状态藏在 tab** | 切到“字幕”tab 才看见字幕，切到“会议”才看见议程 | 控制室“single source of vital information” [S19]；PA 要一直看计时 [S9] | 字幕完整 feed 在 tab；议程在顶栏但下一项缺失 | 最后一行字幕/音频表/REC/下一项常驻；完整 feed 进 tab |
| 10 | **PGM 是“重建”不是“实况”** | 操作员以为看到的是观众看到的，实际可能不一致 | TriCaster Look Ahead WYSIWYG [S6]；Eyevinn PVW fully composed [S16] | PGM 用 state+frame+card 拼；PVW 标“预览示意” | PGM 接真实 program feed/大屏截图；否则打“重建”水印并禁用“已确认” |
| 11 | **两个黑场/两个安全路径** | “黑场场景”和 PANIC 都变黑，语义重叠 | ATEM FTB 独立 [S1]；VOA black→graphic [S13] | 黑场 tile + PANIC 都能黑 | 一个 FTB + 一个 PANIC，职责写清 |
| 12 | **布局漂移/目标太小** | 高压下找不到按钮；拖拽/重排破坏肌肉记忆 | Winsted: 高压下鼠标找图标更难 [S19]；ATEM 固定行 [S2] | 固定 tile，TAKE 大；但 PANIC 在右栏 | 固定位置；安全区与高频区相邻；目标≥44px |

---

## 8. 哪些电视台特性不该照搬

| 特性 | 为什么不该照搬 | 鲲语应该怎么做 |
|---|---|---|
| **30–100 路输入 / 多 bank** | 没有摄像师/EVS/多机位；source 越多，PVW 选择越慢；TriCaster 用 Alt/Ctrl 切 bank，认知负担高 [S6] | 6 个场景 + 数字人 + 1 层 overlay；最多 8 个可点项 |
| **M/E、MiniME、re-entrant key** | 单层会议画面不需要多层合成；Ross 的 MiniME transition 甚至不能 preview [S7] | 一个 base scene + 一个 lower-third/emergency overlay |
| **多 DSK / 多 keyer** | 5 层 DSK 是演播室包装；会议只需要 1 个名牌/1 个提示条 | 1 层 overlay，ON AIR/AUTO 两个动作 |
| **T-bar / partial transition** | 单人没有双手；partial transition 会产生“半切”状态；TriCaster 明确拖到一半会 partial [S6] | 只 cut/fade；过渡时长固定；不做手动 T-bar |
| **PREV TRANS / transition preview** | 静态场景没有复杂过渡；FTB 本身就不能 preview [S1]；只有 overlay fade 才需要 | 不做通用 PREV TRANS；overlay 可做一次“预演” |
| **Wipe/DVE/Stinger/Merge** | 与红白灰品牌不一致；Stinger 需要额外素材和 alpha [S3] | 只 cut/fade；品牌动效由大屏模板负责，不由 switcher |
| **每路 audio mixer / AFV matrix** | 没有音频师；多路推子会制造“调错”的机会 | 一个 program mute + 一个电平表 + per-scene 音频策略 |
| **Camera tally/GPO** | 没有摄像师；数字人不需要红绿灯 | source health tally：数字人/舞台/大屏/录制 |
| **Macro/Memory bank/EMEM** | 6 个固定场景不需要记忆库；宏会隐藏状态 | 预置场景 + 固定按钮；命令记录可审计 |
| **Aux bus / 40 tile multiview** | 单人看不过来；PGM/PVW 两块足够 | PGM 大、PVW 小、source tile 固定 |
| **Transition rate/chaining** | 会议不需要 1s/2s 多档；rate 会变成隐藏状态 | 固定 0.3–0.5s fade；UI 写明 |
| **“Express mode” 一按钮** | 这不是“电视台特性”，而是简化模式；TriCaster 明确给 volunteer/less experienced operator 用 [S6] | 可借鉴：默认“安全模式”，高级功能折叠 |

**该抄的**：PGM/PVW 双总线、Look Ahead Preview（WYSIWYG）、独立 FTB、tally、rundown/cue、一层 DSK、AFV、Express 式简化、固定物理位置。

---

## 9. 会议/企业活动 vs 新闻/体育

| 维度 | 新闻 | 体育 | 企业会议/活动 | 对鲲语的含义 |
|---|---|---|---|---|
| **驱动** | 编辑判断/突发；running order 可能 30 秒前改 | 赛事进程/实时 | 议程/run of show；speaker slot | 以议程为骨架，但要有 cue 级状态变化 |
| **时间** | hard out/backtime 极严；over/under 红色 | 比赛时钟/暂停 | 场地/直播 hard out；speaker 超时 | 顶栏要当前项剩余 + 下一项 + hard out |
| **crew** | director/TD/PA/audio/graphics/playback 分工 | 多机位/慢动作/replay | 单人或小团队；同一人兼 slides/chat/client | 默认值 > 控制项；不能堆面板 |
| **观众** | 屏幕外公众 | 屏幕外+场内 | 场内大屏 + 远程直播；confidence monitor/IMAG | PGM 是大屏；PVW 是“下一屏”；没有 camera tally |
| **内容** | 新闻 package/lower third/breaking | 比分/慢动作/赞助 | slides、speaker support、Q&A、name card | lower third/问题卡是核心；不是“镜头选择” |
| **失败** | 公开、即时、永久 | 公开、即时 | 通常场内/私域，但仍是 live；无 pause | 应急要快，但不一定上新闻；备用卡/黑场足够 |
| **排练** | 演播室 rehearsal/dry run | 赛前 rehearsal | tech check/walkthrough/full technical rehearsal | 预检 + 彩排模式；AI 语音/LLM 要预演 |
| **图形** | 品牌包装/lower third | 比分/统计 | speaker name/title、question card、agenda | 一层 overlay + 全屏卡 |
| **音频** | 混音/AFV/mic | 现场声/评论 | room PA + stream；mic swap | program mute + 电平 + 场景音频策略 |
| **AI 主持** | 无 | 无 | 预写/生成、TTS/LLM、延迟、可能答错 | 必须“预览→发送”，不能自动播 |

**从业者观点**：一位从广播新闻转到 corporate event 的作者说，corporate event production 更像“15 年前的电视新闻”，因为“the programme goes out at the scheduled time regardless of what's happening in the gallery”；但 corporate 往往把 contingency planning 当可选，而“In broadcast, it isn't optional. It's the job.” [S30]

AT Productions 的三分法也值得记住：
- **AV makes the room function technically.**
- **Event production makes the whole experience work.**
- **Broadcast production shapes the remote audience experience.**
[ S31 ]

鲲语同时在做“room”（大屏/数字人）和“remote”（host.html 直播/录制），所以不能只按 AV 思路做“播放器”，也不能按电视台做“30 路 switcher”；它是 **event production + 一层 broadcast discipline**。

### 9.1 AI 数字人的特殊性（推断，基于以上事实）

| 维度 | 真人主持 | AI 数字人 | 产品含义 |
|---|---|---|---|
| 源 | 摄像师/机位 | 渲染/TTS/LLM/ASR 四条链路 | 需要 source health + 帧龄 + 失败降级 |
| 表演 | 即兴、可被 floor manager cue | 预写/生成，不能即兴 | 必须 preview 文本；不能自动播 |
| 延迟 | 实时 | TTS/渲染有 0.1–2s+ 延迟 | “发送”后要显示“生成中/播放中/失败”，不能假装即时 |
| 错误 | 说错可道歉 | 答错/幻觉/音色错/缓存 miss | 预览、打断、回退、固定话术缓存 |
| 中断 | 主持可被打断 | 需要 stop/interrupt；当前有 | 保留一键打断；打断后回到安全态 |
| 备播 | 主播可 fill | 只能播预置卡/缓存 | 品牌待机、应急卡、固定缓存是必需 |
| tally | 摄像师看红/绿 | 数字人不需要；操作员需要 PGM/PVW | source health + PGM/PVW 边框 |

**结论**：AI 主持不是“一个摄像头”，而是“一个会说话、会答错、会延迟的 source”。编导台的核心不是“切镜头”，而是 **“准备一句话 → 预览 → 送上大屏 → 确认真的在说 → 出错能停”**。

---

## 10. 对当前编导台的具体改造清单

### 10.1 P0（不做会出事故/不可信）

| ID | 改动 | 具体动作 | 验收 |
|---|---|---|---|
| **P0-1** | **PGM 接真实节目输出** | 从舞台/大屏取真实合成帧（或服务端合成缩略图）；若只能重建，PGM 打“状态重建”水印，且不得显示“已确认” | PGM 与舞台截图逐帧比对，差异 0；断链时显示最后帧+帧龄 |
| **P0-2** | **应急一键化** | 把 FTB/PANIC/RECOVER 移到切播条；PANIC 按住 400ms；去掉模态确认；RECOVER 一键；状态锁存 | 演练：PANIC <1s 到安全卡；无误触；RECOVER <1s |
| **P0-3** | **独立 FTB** | 新增 FTB 按钮（红/白黑场样式），按一次淡到黑，再按淡回；音频可选跟随；从 6 场景中移除“黑场” | FTB 一键到黑；再按恢复；状态常显；TAKE 与 FTB 关系写清 |
| **P0-4** | **状态三态 + 帧龄** | 所有关键状态显示 “N s 前”；live/stale/unknown 三态；正常中性、警告琥珀、失败红；stale 时禁用 TAKE/降级 | 断网/冻结 2s 内变 stale；不出现假绿；操作员能说出“这是几秒前” |
| **P0-5** | **红色语义收敛** | 红只给 PGM/on-air + 危险/失败；接管/发送/普通主操作改中性；PANIC 加 hazard 图形；所有红/绿配文字/形状 | 色盲模拟下仍能分辨 PGM/PVW/PANIC；不再“满屏红” |
| **P0-6** | **AI 播报预览队列** | chat 先生成文本到“待播”区，操作员确认后发送；voiceAutoSend 默认关闭/移除；显示生成中/播放中/失败 | 任何 AI 文本上屏前都经过一次人工确认；自动播报为 0 |

### 10.2 P1（体验/专业度）

| ID | 改动 | 具体动作 | 验收 |
|---|---|---|---|
| **P1-1** | **下一项/rundown 常驻** | 顶栏加“下一项 + 起始时间 + 剩余”；会议 tab 变 cue sheet（每项 scene/audio/caption/owner） | 操作员不点 tab 就能看到下一项；彩排可走 cue |
| **P1-2** | **lower third 独立 overlay** | 把“嘉宾名牌”从 scene 改为 overlay：ON AIR toggle + AUTO；PVW 显示合成后的“数字人+名牌” | 可在数字人直播中单独上/下名牌；不改变 base scene |
| **P1-3** | **场景音频/字幕策略** | 每个 scene 定义 audio/caption 目标；TAKE 应用；PVW 摘要写“将静音/将关字幕”；显示主音频表 | 切到待机/黑场不会残留 TTS；切回数字人恢复 |
| **P1-4** | **不可逆动作确认/undo** | 清字幕→10s undo；停录制→确认；进大屏→确认/按住；退出→一键 | 误点可恢复；审计有记录 |
| **P1-5** | **flip-flop** | TAKE 后 PVW 自动变旧 PGM，标“上一节目”；保留 rollback 历史 | 切名牌后 PVW 自动回数字人；一次 TAKE 回切 |
| **P1-6** | **去掉 PGM 闪白/呼吸** | PGM tally 稳定红；TAKE 反馈只动边框/灯；正常状态不 pulse | 直播画面不被 UI 动画遮挡；异常才动 |
| **P1-7** | **租约与草稿保护** | 显示租约剩余秒数/续约状态；失权时保留本机草稿（只读、标 stale），不要直接丢弃 | 网络抖动后草稿还在；可重新接管后继续 |
| **P1-8** | **字幕最后一行常驻** | 顶栏/底部显示最后一句 + on/off；完整 feed 留 tab | 不切 tab 也能知道观众看到什么字幕 |
| **P1-9** | **预检语义分层** | 未开播：NO-GO 阻断/强警告；已直播：NO-GO 只提示“降级”，不阻断应急 | 不会因为预检红而无法 PANIC |
| **P1-10** | **彩排模式** | 一个“彩排”开关：PVW 可走、PGM 不切、计时模拟；退出时确认 | 新人可练；不碰大屏 |

### 10.3 P2（专业增强）

| ID | 改动 | 说明 |
|---|---|---|
| P2-1 | 固定键盘映射 + 可选 Stream Deck | TAKE/FTB/PANIC/mute/lower-third/rollback；按钮可显示 live thumbnail（vMix 做法 [S3]） |
| P2-2 | PGM 大 / PVW 小 | 按 Winsted 30° cone 和“single source of vital information”，PGM 应占主视觉；PVW 次级但同屏 [S19] |
| P2-3 | 删除重复“会议”tab | 议程已在顶栏；tab 只留 cue sheet/纪要入口 |
| P2-4 | 播报面板可折叠/抽屉 | 避免长期占用安全区；发送前预览 |
| P2-5 | 帧率/延迟显示 | 显示 stage frame age、TTS first-audio、render latency；只读 |
| P2-6 | 品牌“安全卡”预置 | 固定缓存/品牌待机/应急卡在 preflight 里验证；一键可达 [S14] |

### 10.4 绝对不要改的（已做对）

- 不改红白灰品牌；不引入蓝/绿主色。
- 不把 PGM/PVW 合并成一个“大预览”；不把草稿直接 TAKE。
- 不取消单写者租约/审计/rollback；不把 takeover 做成无确认。
- 不把“黑场”做成自动切播；不把 PANIC 做成 hover 才出现。

---

## 11. 验收与度量

### 11.1 产品度量

| 指标 | 目标 | 测法 |
|---|---|---|
| 误 TAKE 率（错场景/空切） | 0 / 100 次彩排 | 彩排脚本 + audit log |
| 应急到位时间（PANIC/FTB） | <1s | 计时演练 |
| 恢复时间（RECOVER） | <2s | 计时演练 |
| stale 发现时间 | <2s | 断网/冻结注入 |
| PGM 与实际大屏差异 | 0 帧 | 截图比对 |
| 不可逆误操作 | 0 / 90min | undo/confirm 审计 |
| 操作员主观信任 | ≥4/5 | 5 人问卷 + 访谈 |
| 认知负荷（NASA-TLX） | 比当前降 20% | 对照实验 |

### 11.2 演练脚本

1. **90 分钟会议**：20 次场景切换、5 次 lower third、3 次问题卡、2 次待机、1 次黑场。
2. **事故注入**：数字人渲染断 5s、TTS 失败、LLM 答错、ASR 中断、舞台页面刷新、网络 10s 断、lease 被接管。
3. **应急演练**：PANIC→RECOVER、FTB→淡回、切备用卡→回数字人。
4. **可访问性**：色盲模拟、键盘-only、1024×768、390×844。
5. **门禁**：沿用 `tests/tools/show_control_gate.py`，新增 UI 断言（真实 PGM 标识、FTB、三态状态、红色语义、speech 预览）。

---

## 12. 来源清单

> 阅读级别：**全文** = 抓到正文并逐段读；**部分** = PDF 只抓到部分页/只读关键页；**摘要** = 只用搜索摘要/手册摘录核对，未逐页打开。所有 URL 访问日期 2026-12-07。

| ID | 来源 | 类型 | 用于 | URL | 阅读 |
|---|---|---|---|---|---|
| S1 | Blackmagic ATEM Mini Installation and Operation Manual（manualslib 镜像 pp.31–34） | [M] | PGM/PVW、CUT/AUTO、FTB、DSK、PREV TRANS | https://manualslib.mx/manual/179322/Blackmagic-Design-Atem-Mini.html?page=31 | 全文（关键页） |
| S2 | Blackmagic ATEM Control Panels Manual | [M] | 面板行布局、Program 红/Preview 绿、program bus 禁止 double-press | https://documents.blackmagicdesign.com/UserManuals/ATEM_Control_Panels_Manual.pdf | 摘要 |
| S3 | vMix 26 User Guide（PDF） | [M] | Cut/Quick Play/FTB/T-Bar、Stream Deck、快捷键 | https://wwwregister.vmix.com/help26/vMixUserGuide.pdf | 全文 |
| S4 | vMix Control Surface（HTML） | [M] | Preview/Program 行、ALT overlay、Take/FTB/T-Bar | https://m.vmix.com/help27/vMixControlSurface.html | 全文 |
| S5 | vMix Audio Mixer（HTML） | [M] | “Automatically Mix Audio”/Follow | https://www.vmix.com/help30/Mixer.html | 全文 |
| S6 | NewTek TriCaster TC1 User Guide（PDF） | [M] | PGM/PVW rows、Look Ahead Preview WYSIWYG、FTB、Take/Auto、Follow Program Video | https://downloads.newtek.com/LiveProductionSystems/TC1/VizTCStudio.pdf | 全文 |
| S7 | Ross Carbonite 15.6 User Manual | [M] | Auto hold/abort、transition preview 限制、Bus Map/Shift | https://documentation.rossvideo.com/files/Manuals/Production%20Switchers/Carbonite/Manuals/Carbonite-Manual%284802DR-110%29.pdf | 摘要 |
| S8 | Grass Valley Kayenne/Karrera K-Frame User Manual v14.2 | [M] | Trans PVW/LAP、PST Black、M/E | https://wwwapps.grassvalley.com/docs/Manuals/switchers/kayenne/071-8963-01-AD_Kayenne_Karrera_GV_Korona_K-Frame_User_v14.2.pdf | 摘要 |
| S9 | University of Surrey TV Studio Operational Responsibilities | [S/P] | Director/Producer/PA/VM/Floor Manager 分工、排练、计时 | https://dmm.pages.surrey.ac.uk/docs/facilities/TV%20Studio/op-resp/ | 全文 |
| S10 | RTS Working Lives: Vision Mixer Ian Rowan | [P] | 手眼协调、脚本变化、live 压力、panic internally | https://rts.org.uk/article/working-lives-vision-mixer-ian-rowan | 全文 |
| S11 | EBU Role Code Classification Scheme | [S] | Technical Director/Floor Manager/Vision Mixer 定义 | https://www.ebu.ch/metadata/ontologies/skos/ebu_RoleCodeCS.htm | 全文 |
| S12 | BBC Engineering Information 7（PCR 控制位） | [S] | Director/VM/PA/TM 同室、direct line-of-sight | https://bbceng.info/Eng_Inf/eng-inf-files/EngInf7.pdf | 部分 |
| S13 | VOA Best Practices Guide 2019，Appendix Control Room Emergency Procedures | [S] | 应急顺序：中断声明→FTB→full-screen graphic→TVMC 接管 | https://docs.voanews.eu/en-US-INSIDE/2019/03/21/36fbad3d-beb5-4097-9163-2168662ac292.pdf | 全文（pp.101–103） |
| S14 | USAGM/VOA TV Production Guide 2015 | [S] | work ahead、one voice、don't dwell、rundown、backup | https://www.governmentattic.org/43docs/USAGMtvProductionGuide_2015.pdf | 全文（关键页） |
| S15 | NWK “Tally Lights Explained” | [P] | 红 PGM/绿 PVW、角色、迟到 tally 更糟 | https://nwkglobal.com/guides/tally-lights-explained/ | 全文 |
| S16 | Eyevinn/strom Vision Mixer Operator Guide | [M/P] | 软件 switcher：PVW never on air、atomic take、flip-flop、FTB cancel | https://github.com/Eyevinn/strom/blob/main/docs/VISION_MIXER_OPERATOR_GUIDE.md | 全文 |
| S17 | MediaCollege “Vision Mixer” | [P] | program bus/preview bus 定义 | https://mediacollege.com/video/production/vision-mixer/ | 全文 |
| S18 | Takeone Complete Control Room Planning Guide | [P] | director 居中、TD 相邻、linear 3–5 人、monitor wall | https://www.takeone.tv/wp-content/uploads/2025/12/Takeone-Complete-Control-Room-Planning-Guide.pdf | 全文 |
| S19 | Winsted Human Factors in Control Room Design | [H] | 30° cone、2×–6×、<28"、高压下点击困难、single source | https://img.controlglobal.com/files/base/ebm/controlglobal/document/2022/08/1661890235935-130226winstedhumanfactorscontrolroom.pdf | 全文 |
| S20 | Schneider Electric “Situational Awareness” white paper | [H] | 颜色多义、色盲、动画滥用、正常状态安静 | https://img.controlglobal.com/files/base/ebm/controlglobal/document/2022/08/1661890062528-150813schneidersituationalawareness.pdf | 全文 |
| S21 | Azimuth “Grey Is Not Green” | [H] | stale/unknown、grey vs green、“silence sounds like good news” | https://azimuthnoc.com/blog/grey-is-not-green/ | 全文 |
| S22 | PureTensor “Make It Go Red” | [H] | false-green、不可证伪的绿、监控信任 | https://puretensor.ai/blog/make-it-go-red-false-green-monitoring | 全文 |
| S23 | Nielsen Norman Group “Confirmation Dialogs Can Prevent User Errors — If Not Overused” | [H] | 确认框滥用、盲点 Yes、undo | https://www.nngroup.com/articles/confirmation-dialog/ | 全文 |
| S24 | MIT 6.831 Lecture 5 “Errors and User Control” | [H] | confirmation 训练盲点、undo 优于 confirm | https://ocw.mit.edu/courses/6-831-user-interface-design-and-implementation-spring-2011/c128f3f30504b11bd9cfb27e85e2324e_MIT6_831S11_lec05.pdf | 摘要 |
| S25 | Runsheet “How to Call a Show” | [P] | standby→go、silence 不是确认、call time | https://runsheet.show/guides/how-to-call-a-show | 全文 |
| S26 | Rundown Studio “Showcalling 101” | [P] | show caller 任务、小团队合并、rundown | https://rundownstudio.app/blog/showcalling-101-basics-and-software/ | 全文 |
| S27 | Heuvelman “Show caller, director and technical producer” | [P] | 三角色区分、可合并、职责仍要覆盖 | https://www.heuvelman.nl/en/knowledge-base/show-caller-director-and-technical-producer-what-is-the-difference/ | 全文 |
| S28 | Corporate Optics “Technical Director Responsibilities” | [P] | corporate TD、run of show、recovery 口径 | https://www.corporateoptics.com/blog/technical-director-responsibilities-corporate-event | 全文 |
| S29 | Baltimore AV “How to Write a Run of Show” | [P] | agenda=time blocks / ROS=state changes、五条开场 cue | https://baltimoreavcompany.com/insights/run-of-show-guide/ | 全文 |
| S30 | LiveStream+ “What broadcast television taught me about corporate events” | [P] | corporate vs broadcast、单操作员 overload、preparation is production | https://www.ihaveastream.co.uk/insights/broadcast-lessons-corporate-events/ | 全文 |
| S31 | AT Productions “AV vs Event vs Broadcast” | [P] | AV/event/broadcast 三分法 | https://atproductions.tv/the-difference-between-av-event-production-and-broadcast-production | 全文 |
| S32 | Avera Production Manager job posting | [P] | Stage Manager/Show Caller/TD/Producer 合并 | https://averaav.ca/wp-content/uploads/2026/11/Production-Manager-23-11-202695.pdf | 全文 |
| S33 | Kickoff Events Run of Show template | [P] | cue key、confidence monitor/timer、one owner、go/no-go | https://kickoff.events/templates/run-of-show/ | 全文 |
| S34 | Avid MediaCentral “Show Timing” | [M] | Hard Out/Over-Under/Backtime、超时红色 | https://mediacentral.avid.com/mccux/Content/MCUX_Users_Guide/Show%20Timing.htm | 全文 |
| S35 | Eventide BD600+ manual（PANIC/DUMP） | [M] | 应急按键、hold-to-mute、panic 语义 | https://cdn1.soniccircus.com/uploads/Eventide-BD600W-HD-Synchronization-Dump-Broadcast-Delay-user-manual.pdf | 摘要 |
| S36 | ISA-18.2 / ISA High-Performance HMI | [S/H] | stale alarm、颜色一义、正常安静 | https://www.isa.org/standards-and-publications/isa-standards/isa-18-series-of-standards | 摘要 |
| S37 | Ross Video Community “Tally behavior” | [P] | tally 延迟/协议可靠性 | https://rossvideo.community/t/tally-behavior/11251 | 摘要 |
| S38 | Reddit r/VIDEOENGINEERING “REMI Tally” | [P] | “video latency kills tally purpose” | https://www.reddit.com/r/VIDEOENGINEERING/comments/1o54byi/remi_tally/ | 摘要 |

**阅读统计**：全文/关键页 **29 个**；部分/摘要 **9 个**（S2、S7、S8、S24、S35、S36、S37、S38，以及 S12 的部分 PDF）。最关键的 5 个：S1、S6、S13、S14、S16。

---

## 附录 A：关键原文摘录（只列我实际读到的）

> 这些短引文用于核对结论；中文为报告作者翻译/概括，英文为原文。

**PGM/PVW**
- ATEM S1 p.31: Program bus “hot switch background sources to the program output”；on-air source “illuminated red”；Preview bus “select a background source on the preview output”；selected source “illuminated green”；preview source “sent to the program bus when the next transition occurs.”
- TriCaster S6 p.102: “The Preview row ... Selections determine which source is queued up for display in the Background layer by a subsequent (BKGD) Take or Transition operation.”

**Look Ahead / WYSIWYG**
- TriCaster S6 p.122–123: “Instead of showing just one video source ..., it displays what the outcome of a Take operation applied to all currently delegated video layers would be” ... “In other words, ‘what you see is what you will get’ — after performing the next Take or Auto operation as currently configured.”
- Eyevinn S16: “PVW is fully composed and rendered to the multiview, but never reaches the PGM output until you explicitly take it.”
- Eyevinn S16: “Pressing Take swaps PVW ↔ PGM atomically.”
- Eyevinn S16: “The previous PGM source automatically becomes the new PVW — never any dead air or in-between state.”

**FTB**
- ATEM S1 p.33: “The FTB button will fade the whole program video output to black at the rate specified in the fade to black RATE window.” “Once the program output has been faded to black, the FTB button will flash red until it is pressed again.” “Doing so will fade up from black at the same rate.” “A fade to black cannot be previewed.”
- vMix S3 p.22: “The Output window will not be affected by the Fade to black in order to make it easier to queue up a source for later.”
- TriCaster S6 p.111: “FTB ... a final video layer added above all others before Program output, completely obscuring everything below it.” “As a memory aid, the FTB button pulses during operation.” “Hiding or displaying FTB triggers both Autoplay and Audio Follow Video ... It also fades Master Audio to mute when displayed, and back up again when hidden.”
- Eyevinn S16: “A take while FTB is active automatically cancels the FTB.”

**Transition / PREV TRANS**
- ATEM S1 p.32: “The AUTO button will perform the selected transition at the rate specified in the 'rate' display.” “The PREV TRANS button enables the preview transition mode.” It lets operator “verify a mix, dip, wipe or DVE transition by performing it on the preview output using the fader bar”; preview output matches program output, “confirm you are going to get what you want.”
- vMix S3 p.19: “The Cut button instantly swaps the Preview Window with the Output Window without any delay or transition effect.”
- vMix S3 p.29: “The Fade Bar (also known as a T-Bar) ... allows you to manually transition from the Preview Window and the Output Window.”

**DSK / AFV**
- ATEM S1 p.33: “The ON AIR button is used to cut the DSK on or off air and indicates whether the DSK is currently on or off air.” “The AUTO button will mix the DSK on or off air at the rate specified in the DSK 'rate' window.”
- TriCaster S6 p.192: “Audio for sources with Follow Program video enabled ... is automatically removed from mixed outputs until one or more specified video sources are displayed on Program Output.” “When the corresponding video source is not displayed on output, the audio source’s VU meter level is displayed as grayscale.”
- vMix S3 p.44: “Fade To Black includes Audio ... the audio will fade in or out if this option is ticked.”

**Tally**
- NWK S15: “A light that arrives one second late is worse than no light, because the operator trusts it.”
- NWK S15: Red “means the camera is on Program, the picture the audience sees.” Green “means it is on Preview, the next one to go.”
- Eyevinn S16: PVW borders/badges “Green”; PGM “Red”; big displays carry “PVW”/“PGM” labels.

**Roles / operations**
- Surrey S9: Director “Directs the vision mixer during rehearsal and leads them during the show”; “Decides on the next shot, VT, graphic, or other source to be used next”; “Rehearses the studio before the show.”
- Surrey S9: Producer “In charge of the content of the programme”; “Has editorial control of the order of the programme content.”
- RTS S10: “It’s an exercise in hand-eye coordination, and an ability to cope with lots of script changes is necessary.” “That’s when you need to panic internally but never externally.”
- EBU S11: Technical Director “has overall responsibility for the operations.”
- BBC S12: “The desks and monitor stacks are positioned so as to allow direct line-of-sight between the Director and the staff seated at the desk in the Production Control Room...”
- Takeone S18: “The director typically sits center position with clear sightlines to the monitor wall. The technical director operates the video switcher immediately adjacent to the director.”

**Rundown / calling**
- USAGM S14: “the Director and TD are always working ahead in the rundown and preparing for what’s coming next.”
- USAGM S14: “DON’T DWELL ON A PROBLEM THAT IS NOT INSTANTLY FIXABLE. MOVE ON TO THE NEXT ELEMENT IN THE RUNDOWN.”
- USAGM S14: “Except for the Director, no one in the control room uses the words ROLL, TRACK, TAKE KEY or ANIMATE.” “Crew should hear only one voice throughout the program.”
- Runsheet S25: “Standby, then go. Every cue gets two calls”; “Silence on comms is not confirmation.”
- Baltimore S29: “An agenda is a list of time blocks. A run of show is a list of state changes.”
- Kickoff S33: “Give every row one owner; shared ownership means nobody calls it.”
- Avid S34: Hard Out Clock “displays the time to next manual set time”; Over/Under “displays the amount of time the show is over or under.”

**Emergency**
- VOA S13: “Director or TD fades to black on anchor and fades up on generic VOA full screen graphic.” “Using the same graphic, TVMC takes control of the path seamlessly when ready.”
- VOA S13: “This Emergency evacuation guide ... is for real emergencies, and when there is any doubt please respond as though it is a real emergency.”
- Corporate Optics S28: “When a cue fails, the TD shifts from execution to recovery while keeping the show moving.” Intercom calls should “name the fault, assign the department, confirm recovery, and move on.”

**HCI / trust**
- Schneider S20: “If the same color has multiple meanings then the operator will often become confused about the information that is being communicated.”
- Schneider S20: “The utilization of animations should be with the deliberate intent of drawing the operator’s attention and not just to make an impressive visualization.”
- Azimuth S21: “Grey is not green.” “If the answer is not ‘just now’, it should not be green.” “Stale data is a status your monitoring last confirmed some time ago and is still displaying as if it were current.”
- PureTensor S22: “A monitoring control that cannot fail is indistinguishable from a monitoring control that is working.”
- NN/g S23: “if you warn people too much, they stop paying attention.”
- NN/g S23: When asked “Are you sure you want to do this?” without details, users “hit Yes without further thinking.”
- MIT S24: “To delete something, the user will learn to push Delete and then OK, without reading or even thinking about the confirmation dialog!” “In general, reversibility (i.e. undo) is a far better solution than confirmation.”

**Corporate vs broadcast**
- ihaveastream S30: “the programme goes out at the scheduled time regardless of what’s happening in the gallery.” “the preparation is the production.”
- AT Productions S31: “AV makes the room function technically.” “Broadcast production shapes the remote audience experience.”
- Avera S32: “Act as a Stage Manager, Show Caller, Technical Director, and Show Producer as required.”

---

## 附录 B：当前编导台代码审计（只读）

| 文件 | 位置 | 现状 | 与本报告关系 |
|---|---|---|---|
| `web/console.html` | 58–109 | 顶栏/控制权条/议程/剩余 | 缺下一项/hard out |
| `web/console.html` | 114–177 | PGM/PVW 等大 16:9，PGM 红 tally | PGM 需真实 feed；PVW 需音频/字幕摘要 |
| `web/console.html` | 190–221 | 6 场景 tile，含 blackout | blackout 应改独立 FTB |
| `web/console.html` | 237–253 | 回切 + TAKE（Shift+Enter） | 缺 FTB/PANIC/RECOVER |
| `web/console.html` | 255–296 | 字幕/预检/命令/会议 tabs | 最后一行字幕/音频表/下一项应常驻 |
| `web/console.html` | 299–390 | 右侧信号链 + 安全 + 播报 | 安全区太远；播报缺预览队列 |
| `web/console.html` | 423–432 | 通用确认 dialog | PANIC/RECOVER 不应走 modal |
| `web/assets/console.js` | 302–374 | `renderScenes`：PGM 用 state+frame+card 重建；`staleFrame` 只在 speaking 时检查 | P0-1/P0-4 |
| `web/assets/console.js` | 764–780 | `safetyAction`：PANIC/RECOVER 均 `confirmAction` | P0-2 |
| `web/assets/console.js` | 897–912 | `sendSay`/`interruptSay`；无预览队列 | P0-6 |
| `web/assets/console.js` | 1292–1295 | 语音识别后 `voiceAutoSend` 可直接 `sendSay` | P0-6 |
| `web/assets/console.js` | 1327 | `btnCaptionsClear` 一键清空 | P1-4 |
| `web/assets/console.js` | 1386–1390 | Shift+Enter TAKE，输入框/对话框保护 | 合理；缺其他快捷键 |
| `web/assets/console.js` | 1409 | 1.5s 轮询；`stateAt<5500` 判断 | 需显示帧龄/三态 |
| `web/assets/console.css` | 358–365 | PGM 红边 + tally breathe | 稳定红更专业 |
| `web/assets/console.css` | 1117–1118 | `take-flash` 全 viewport 闪 | 不应遮 PGM |
| `web/assets/console.css` | 662–669 | panic 红色样式 | 与 PGM/错误红同义，需 hazard 形状 |

---

**一句话总纲**：真实编导台卖的不是“功能多”，而是**“我看到的 PGM 就是观众看到的；我按下的 TAKE 就是刚刚发生的；我按下的 PANIC 一定比对话框快。”** 鲲语已经做对了“草稿不直接上屏、舞台确认才显示、单写者租约、审计、回切”，下一步要把 **PGM 真实化、应急一键化、FTB 独立化、状态三态化、红色收敛化、AI 播报预览化** 做完；同时坚决不把电视台的 30 路/M/E/T-bar/多 DSK 搬进来。
