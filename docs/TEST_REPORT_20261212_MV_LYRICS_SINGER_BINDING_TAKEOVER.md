# TEST_REPORT 20261212 — MV 歌词逐句对齐与演唱者绑定（接手续作，中途终止）

> 状态：**建设中途终止**（2026-12-12，agent 额度用尽，按用户指示停止）。本轮**没有提交、没有推送**，
> HEAD 仍为 `e07b5c91b5bb700ee97732d1fc5172ae366a349d`（`main`），全部成果与半成品都在工作区里，未提交。
> 接手同一任务的下一个 agent 请读 `docs/handoff-mv-lyrics-singer-binding.md`。
>
> 口径：本报告只写实际跑过的结果。没跑的写 NOT RUN，没定位的写「原因未定位」，不用定向结果冒充全量。


> **后续（2026-12-12 接手收尾后补记）**：本报告记录的是**上一棒中止时**的状态。
> 接手的一棒已完成剩余验收、回归、真实审片校准与日常环境交还，并在 `main` 上提交了
> `747f88fd feat(mv): 歌词逐句时间对齐与演唱者绑定`（未推远端）。
> 最新分层结论见 `docs/ACCEPTANCE_20261212_MV_LYRICS_SINGER_BINDING.md`，
> 实施说明见 `docs/IMPLEMENTATION_20261212_MV_LYRICS_SINGER_BINDING.md`。

## 1. 一眼看清

| 项 | 现在的真实状态 |
| --- | --- |
| 定向测试 `test_mv_lyrics_singer_binding.py` | 10 / 10 通过 |
| 定向测试 `test_mv_audio_analysis_lifecycle.py`（本轮新建） | 11 例中 **9 过、2 败**（原因高度可疑是测试文件自身漏导入，见 §4.3，未复验） |
| MV / compiler / 删除 / 工作区卫生关联回归（16 个模块） | 退出码 0，无 FAILED / ERROR（跑在最后三处改动之前，见 §4.2） |
| compiler 1.3.0 输出逐字节一致 | 864 例输入矩阵，相对接手基线 0 处差异（§4.4） |
| Ruff | 6 处，全部在新测试文件里（4 处超长行、2 处未导入名称）；产品代码无报错 |
| 后端全量 8 分片、前端三件套、Alembic、契约 `--check`、`test_offline_e2e` | **NOT RUN** |
| 真实音频模型评估、真实浏览器、真实 H3、人工带声审片 | **NOT RUN** |
| VLM 审片校准 | **未校准**（钉住文件 `worker.py`、`comfyops/handoff_startup.py` 已改） |
| 提交 | 无。未 `git add`，未 commit，未推远端 |

## 2. 分层口径（方案 §16.1）

| 层次 | 结论 | 说明 |
| --- | --- | --- |
| 纯算法 / 合同测试 | PARTIAL | 解析、分块、聚合、聚类、坐标投影已有用例并通过；§16.2 仍有整类用例没写（§7） |
| 隔离 API / Worker / 替身测试 | PARTIAL | 排队竞态、取消、崩溃恢复、晚到结果、无模型可用已覆盖并通过；采用事务、锁定保护、非演唱模式投影等尚未成测 |
| 真实进程归属（命名 Job） | PASS（定向） | 真实进程正反例 3 例通过；不是模型或 H3 的证据 |
| 真实音频模型测试 | NOT RUN | 本段未运行。前一段 P0 实测所用的样本是 Windows TTS 朗读加合成正弦伴奏，**不是真实歌唱** |
| 浏览器真实操作 | NOT RUN | |
| 真实 H3 测试 | NOT RUN | |
| 人工带声审片 | NOT RUN | |

## 3. 本轮做了什么

接手基线是前任（antigravity）留下的未提交实现。本轮前半段重写了后台分析链路，后半段（上下文压缩之后）做了下面这些。

### 3.1 后半段改动的文件

| 文件 | 改动 |
| --- | --- |
| `backend/shine/mv/api.py` | 5 处概览调用统一传 `settings`，3 个路由签名补 `request`；此前动作返回的 overview 缺 `audio_analysis`，前端同步后歌词/声部面板会显示成「未安装」 |
| `backend/shine/mv/service.py` | `resolve_mv_performance` 改为「采用声部是时间轴，段内显式指派按区间覆盖」；`_segment_performance_facts` 只统计真正进入本段提示词的事实；`save_timeline_segments` 对「指派了不在本段参考里的角色」具名拒绝 `MV_SINGER_TARGET_NOT_BOUND` |
| `backend/shine/h3/compiler.py` | 模式从句收进 `_mode_texts()`；叙事/舞蹈镜头采用分工后**保留原模式从句**，只追加显指派区间的对口型条款（此前会整体替换，把非演唱镜头改成对口型） |
| `backend/shine/comfyops/owned_process.py` | 新增 `CREATE_SUSPENDED` 与 `resume_process_threads(pid)`（既有函数未动） |
| `backend/shine/mv/audio_analysis.py` | 分析子进程改为「挂起创建 → 入命名 Job → 恢复」；`is_mv_audio_stage_gone_for_lease` 分段数判断修正；`_refresh_alignment_plan` 的转写取值修正；`_build_report` 去掉未用参数 |
| `backend/tests/test_mv_lyrics_singer_binding.py` | 加 `analysis_ready` 夹具与带 `settings` 的概览；排队用例按「导入即自动排队草稿分析」的新事实重写 |
| `backend/tests/test_mv_audio_analysis_lifecycle.py` | 新建，11 例（未跟踪） |

### 3.2 前半段已落地（详见交接文档）

`audio_analysis.py` 整体重写（保存点排队、租约覆盖阶段、回写校验版本、崩溃恢复、分离按母带缓存、分离延迟实测与补偿）；`lyrics_alignment.py` 的 LRC 分块边距与跨块去重修正；`sdk_child.py` 的 execution 白名单与延迟测量；`handoff_startup.py` 的 `mv-audio:` 孤儿租约释放分支。

### 3.3 本轮做的实现选择（普通选择自行判断，未经用户逐项确认）

1. 段级 `singing_assignments` 是**区间内完整的画面分工**：覆盖该区间内原有的对口型安排，区间外回到本段模式的规则；`target` 为空的指派表示「这段区间画面无人对口型」。
2. 候选是否失效只看真正影响本段提示词的事实：演唱镜头看区间内声部与歌手映射；叙事/舞蹈镜头只看显式指派区间；空镜不看。别处改一句不会让无关镜头的成片失效。
3. 非演唱镜头的显式对口型走 compiler 1.4.0，原模式从句保留。
4. 能力就绪时，导入母带或保存歌词会自动排队一次后台分析（`queue_mv_audio_analysis_if_ready`）；能力未就绪则什么都不做，手动排片不受影响。
5. 分析子进程先挂起、入 Job 后才运行，保证「阶段结束后无所属存活子进程」的证明严密。

## 4. 测试结果

命令均在仓库根执行，定向写法按 AGENTS.md §5（`--basetemp` 落在 `<测试根>\manual\20261212-mv-lyrics-dev\`，带 `NO_PROXY` 与 `CODEBUDDY_SAFE_DELETE_ENABLED=0`）。

### 4.1 定向（终止前最后一次运行）

```
backend\.venv\Scripts\python.exe -m pytest backend/tests/test_mv_lyrics_singer_binding.py backend/tests/test_mv_audio_analysis_lifecycle.py -q -p no:cacheprovider --basetemp=<测试根>\manual\20261212-mv-lyrics-dev\bt-final
```

- 退出码 1；收集 21 例，**19 通过、2 失败**。日志：`<测试根>\manual\20261212-mv-lyrics-dev\pytest-final.log`。
- 通过的生命周期用例（9）：子进程先入 Job 再运行且孙进程同归 Job；分析子进程真实运行后 Job 为空；孤儿分析租约只在 Job 为空且不再续租时释放；双页签同时排队只留一个任务且调用方事务不丢；阶段中取消要等子进程退出证明；死 Worker 从断点续跑且不抢占活着的子进程；报告文件已写而台账行丢失时只补一次且必须校验通过；旧输入的结果不冒充当前结果；无模型时手动 MV 制作不受影响。
- 证据日志另见同目录 `pytest-r1..r6.log`、`pytest-lc1..lc7.log`。

### 4.2 关联回归

16 个模块（`test_mv_closeout_p101..p205`、`test_mv_concurrency_idempotency`、`test_mv_continuity_retirement`、`test_mv_exposure_untouched`、`test_mv_latent_hold_continuity`、`test_mv_m1_driver`、`test_mv_m2_pipeline`、`test_mv_master_authority`、`test_mv_master_probe_utf8`、`test_h3_compiler`、`test_project_deletion`、`test_workspace_hygiene`）：退出码 0，无 FAILED / ERROR。日志 `pytest-rel1.log`。

**时点限制**：这次回归跑在最后三处改动**之前**——`owned_process.py` 新增挂起恢复、分析子进程改为挂起启动、孤儿租约分段数修正。这三处之后只被生命周期模块的真实进程用例覆盖（已通过），没有被上面 16 个模块复跑。

### 4.3 两个失败用例

| 用例 | 断言原文 | 状态 |
| --- | --- | --- |
| `test_separation_is_done_once_per_master_and_redone_when_its_file_no_longer_verifies` | `assert 'master_fallback' == 'separated_vocals'` | 失败，原因未复验 |
| `test_a_measured_separation_offset_is_compensated_or_flagged_never_assumed` | `assert (None == 4800)` | 失败，原因未复验 |

两例共用同一个现象：在「真实阶段执行器 + 替身模型进程」下，人声分离阶段没有生效，分析回退到了母带。**最可能的原因在测试文件自身**：Ruff 报第 596 行 `make_wav` 未导入，而替身的 `separate` 分支正是调用它来写分离文件；该分支抛错后被阶段执行器接住并转成母带回退，这与两个断言完全吻合。这是推断，**没有修了再跑来证实**。同一文件第 693 行还有 `_referenced_paths` 未导入，即使上一条修好，这个用例也会在这一行再失败。

### 4.4 compiler 1.3.0 逐字节一致

- 方法：把接手基线里四个模式的从句原文重新接在工作区编译器之前，对 4 模式 × 3 音频锁 × 3 接续 × 预热 × 两套参考 × 3 段正文 × 2 导演意图 × 2 语言的 864 组输入逐例比较 `compile_mv` 输出。
- 结果：0 处差异，两侧摘要同为 `9f48ccafd7b48b2e1e94470428dea054c5f9d56e5785f8417e66cacc1bcb01e5`，版本全部是 `shine-h3-mv-compiler/1.3.0`。
- 证据：`<测试根>\manual\20261212-mv-lyrics-dev\verify\compare_mode_texts_result.json`。**仓库里还没有把这个摘要钉成测试**，下次改动 compiler 后需要重跑这个脚本。

### 4.5 Ruff

```
ruff check backend/shine/mv backend/shine/h3/compiler.py backend/shine/voiceops backend/shine/comfyops/owned_process.py backend/shine/comfyops/handoff_startup.py backend/tests/test_mv_audio_analysis_lifecycle.py backend/tests/test_mv_lyrics_singer_binding.py
```

6 处，全部在 `backend/tests/test_mv_audio_analysis_lifecycle.py`：E501（第 390、442、447、613 行），F821 `make_wav`（596）、`_referenced_paths`（693）。其余文件无报错。

## 5. 本轮发现并已修的缺陷

| 缺陷 | 后果 | 修法 |
| --- | --- | --- |
| 排队撞唯一索引时回滚了调用方整个事务 | 导入母带/保存歌词与排队同事务时一起丢失 | 保存点内插入，撞上即复用 |
| 运行中取消被记成 FAILED；租约 240 秒短于阶段超时 | 取消与崩溃恢复判断失真 | 回写校验版本；租约按阶段超时 + 90 秒 |
| 非演唱镜头采用分工后被改成对口型 | 叙事/舞蹈镜头口型错乱 | 投影按模式分流；compiler 保留原模式从句 |
| 分离延迟写死为 0 | 分离人声的时间建议可能整体偏移 | 实测延迟、按可靠性补偿或标记人工核对 |
| LRC 分块双边 4 秒边距 + 跨块去重平局 | 长歌整句串位约 8 秒（算法层修正，未用真实模型复验） | 只分配块起点前 1 秒到块终点的行；去重按保留区与离边距离 |
| `mv-audio:` 孤儿租约没有释放路径；且归属判断的分段数写错 | Worker 崩溃后过期租约永久占着显卡台账（真实进程测试抓到） | 在 `handoff_startup.py` 增加分支；判断改为 3 段 |
| 多处概览调用没传 `settings` | 操作后歌词/声部面板显示成「未安装」 | 5 处路由统一传入 |
| 无歌词路径把分块转写字典整体 `str()` 成文本 | 识别草稿会变成一串字典字面量 | 只取转写文本 |
| ASR 模型 revision 写死；execution 无白名单 | 换版本不失效；可夹带任意字段 | 读目录；白名单校验 |
| 分析子进程先启动再入 Job | 理论上孙进程可能逃逸，退出证明不严密 | 挂起创建、入 Job 后恢复 |
| 段级显式指派会整体替换采用声部 | 指派区间之外的声部凭空消失 | 改为按区间覆盖 |

## 6. 发现但没处理，或需要用户裁决

1. **compiler 1.3.0 的文本并不是已发布版本的文本。** HEAD 上发布的是 `1.2.0`；同期「人声归属」那一轮（未提交）把版本改成 `1.3.0`，同时改了 1.3.0 的文本：新增首帧条款、环境/视频参考措辞、每段正文前置、全局导演意图移到段尾。那一轮自己的交接文档把 compiler 改动列为「待用户裁决、尚未获批」。本轮以接手时的 1.3.0 文本为基准保持不变，**没有动它**；1.3.0 是否应当承载这些改动，需要用户裁决。
2. **真实歌唱样本。** 评估与验收需要有权使用的真实歌曲；前一段 P0 能拿到的只有 TTS 合成样本。用历史作品母带做评估需要用户明确授权。
3. **`leakage_ratio` 启发式存疑。** 现实现是 `1 − 人声RMS/母带RMS`，超过 0.78 即把窗口判为「伴奏泄漏」。在响度大的混音里，正常人声窗也可能被大量拒判。未在真实数据上验证，阈值须按方案 §16.3 用真实样本校准。
4. **`measure_separation_delay` 的符号约定**（延迟为正 = 派生音频滞后母带）没有用人工平移的信号验证过。
5. **VLM 校准未做**，交付时必须写「未校准」。
6. 接手时留存的上一轮分片日志里有 1 例失败（`test_managed_startup.py::test_first_close_fence_refuses_a_service_that_is_not_pristine[not_pristine]`，`httpx.ReadError [WinError 10053]`，疑为环回并发抖动），未单独复跑。

## 7. 还没写的测试（方案 §16.2）

采用（一次事务、并发采用 409、锁定镜头内容不变、旧客户端省略字段）；表演投影与编译（演唱/叙事/舞蹈/空镜 × 画内、画外、和声、句内换人、未确认；latent_hold / internal_cut 下的局部时间）；无关修正不使成片失效；参考音锚点；无歌词的识别草稿路径；长歌分块端到端；文件归属与删除作品；纯函数（派生裁切窗口、LRC 分块边距、去重平局、转写合并、SDK 请求合同）；1.3.0 摘要钉测。

其中一部分我在一次整文件写入时写过，但那次写入的文件是坏的（语法错误并夹入无关文本），存在期间没有跑过任何测试，已删除并按小块重写为现在的 11 例。

## 8. 环境与交还状态

- **提交**：无。HEAD 未变，未推远端。工作区改动清单见 `git status`（25 个已跟踪文件有改动，另有未跟踪文件）。
- **日常栈与日常配置**：本段没有启动或停止日常栈，没有执行任何读写日常数据目录或仓库根 `.env` 的命令；也没有重新做哈希复核。前一段记录的 `.env` 开工快照 SHA-256 以 `931b8bba` 开头。
- **隔离栈**：本段没有启动。
- **进程**：终止前按命令行核对过，没有残留的测试进程（`sleep(120)` 替身、`sdk_child` 均无）。
- **显卡租约**：没有栈在跑，未查询。
- **测试根**：本轮目录 `<测试根>\manual\20261212-mv-lyrics-dev\` **没有清理**，内有 `bt-*` 基线目录、各轮日志、`takeover\`、`verify\`。另有 `<测试根>\acceptance\20261212-mv-lyrics-binding\data\`，里面是指向日常 `comfyops` 目录的 junction——**清理时只能拆链接，不得进入其目标**。
- **竣工清理闸门（AGENTS.md §6.4）**：未执行。

## 9. 证据位置

全部在 `<测试根>\manual\20261212-mv-lyrics-dev\`（不入库）：`pytest-final.log`、`pytest-rel1.log`、`pytest-r1..r6.log`、`pytest-lc1..lc7.log`、`verify\compare_mode_texts_result.json`、`verify\compare_mode_texts.py`、`verify\baseline_mode_chain.txt`、`verify\compare_result.json`（HEAD 的 1.2.0 文本与工作区的差异对照）、`takeover\`（接手时的 diff 与函数快照）。
