# 跨题材真实 LLM 文学与 `shine-h3-compiler/2.10.0` 编译核对明细

## 题材 A：室内双人悬疑文戏《雨夜钟表铺》

- 作品 ID：`39177cb2-8149-421e-aae0-f4bee1d4bf56`；镜头数：**8**；计划总时长：**64.0s**
- `scene_stage`：`has_scene_stage=True`，`actors=2`
  - `layout_summary`: A narrow street-front clock shop at night: a dark wooden counter splits the room, its inner side for the watchmaker and its outer side for customers, with the rain-streaked glass door at the left of the space.
  - `extras_ecology`: No crowd; only the storm outside the glass door and a shopful of silent clocks behind the two leads.
  - 角色锚点 `陈默`：`world_zone=inner side of the wooden counter`，`faces_target=林晚`，`stance=seated behind the counter, hands on the wood`
  - 角色锚点 `林晚`：`world_zone=outer side of the wooden counter`，`faces_target=陈默`，`stance=standing at the counter's customer edge, holding a wet umbrella`
- 视角分布：`['front', 'front', 'reverse', 'front', 'reverse', 'reverse', 'left', 'front']`（含真反打 `reverse`：**True**）
- 机位模板：`['establishing_wide', 'flank_axis_two_shot', 'single_focus', 'single_focus', 'insert_detail', 'single_focus', 'flank_axis_two_shot', 'flank_axis_two_shot']`
- 主焦点：`['{{C2}}', '{{C1}}', '{{C1}}', '{{C2}}', '{{C1}}', '{{C1}}', '{{C2}}', '{{C2}}']`
- `continuity_engine` 裁决：`accepted=True`，refusals=`[]`，warnings=`[]`
- 编译器版本：`['shine-h3-compiler/2.10.0']`；提示词告警数：`0`；`non_diegetic_music`：`['N/A']`

| 镜 | 时长 | `camera_setup` | `focus_subject` | `scene_angle` | `prop_state` | `gaze_target` | 对白 | 告警 |
|---|---:|---|---|---|---|---|---:|---:|
| S1 | 9.0s | `establishing_wide` | `{{C2}}` | `front→left` | `held` | the brass pocket watch | 0 | 0 |
| S2 | 8.0s | `flank_axis_two_shot` | `{{C1}}` | `front→right` | `held, planted_or_placed` | {{C2}}; {{C1}} | 0 | 0 |
| S3 | 7.0s | `single_focus` | `{{C1}}` | `reverse` | `—` | the stopped brass pocket watch | 1 | 0 |
| S4 | 9.0s | `single_focus` | `{{C2}}` | `front` | `—` | the counter top | 2 | 0 |
| S5 | 6.0s | `insert_detail` | `{{C1}}` | `reverse` | `concealed` | {{C2}} | 0 | 0 |
| S6 | 8.0s | `single_focus` | `{{C1}}` | `reverse` | `—` | off-frame toward {{C2}} | 2 | 0 |
| S7 | 7.0s | `flank_axis_two_shot` | `{{C2}}` | `left` | `planted_or_placed, —` | {{C1}}; {{C2}} | 0 | 0 |
| S8 | 10.0s | `flank_axis_two_shot` | `{{C2}}` | `front` | `planted_or_placed, —` | {{C1}}; the rusted silver key | 3 | 0 |

## 题材 B：宏大战争动作戏《香积寺大战》

- 作品 ID：`a4376a39-31ae-45ac-b124-0521baacab31`；镜头数：**8**；计划总时长：**62.0s**
- `scene_stage`：`has_scene_stage=True`，`actors=2`
  - `layout_summary`: A wind-scoured loess slope runs across the frame: the Tang shield wall and spear ranks hold the lower ground on the left, the black-armored rebel horse ranks wait on the higher ground at the right, and the open dusty flat between them is where the two lines collide.
  - `extras_ecology`: Behind the Tang line thousands of shield bearers, a forest of spears and a sea of red banners to the horizon; opposite, dense ranks of black-armored horse; wind-driven dust rolls across the whole flat.
  - 角色锚点 `李嗣业`：`world_zone=lower left, on foot in front of the Tang shield wall`，`faces_target={{C1}} up the slope`，`stance=on foot, both hands braced on a long-handled polearm`
  - 角色锚点 `安守忠`：`world_zone=upper right, mounted on a black horse at the rebel van`，`faces_target={{C2}} down the slope`，`stance=mounted, saber held across the saddle`
- 视角分布：`['front', 'reverse', 'front', 'reverse', 'front', 'left', 'right', 'front']`（含真反打 `reverse`：**True**）
- 机位模板：`['establishing_wide', 'single_focus', 'single_focus', 'single_focus', 'single_focus', 'establishing_wide', 'dynamic_orbit', 'flank_axis_two_shot']`
- 主焦点：`['{{C2}} and {{C1}}', '{{C1}}', '{{C2}}', '{{C1}}', '{{C2}}', 'the two charging armies', '{{C2}} and {{C1}}', '{{C2}} and {{C1}}']`
- `continuity_engine` 裁决：`accepted=True`，refusals=`[]`，warnings=`['FOREGROUND_PARALLAX_CONTAMINATION', 'FOREGROUND_PARALLAX_CONTAMINATION']`
- 编译器版本：`['shine-h3-compiler/2.10.0']`；提示词告警数：`0`；`non_diegetic_music`：`['N/A']`

| 镜 | 时长 | `camera_setup` | `focus_subject` | `scene_angle` | `prop_state` | `gaze_target` | 对白 | 告警 |
|---|---:|---|---|---|---|---|---:|---:|
| S1 | 9.0s | `establishing_wide` | `{{C2}} and {{C1}}` | `front→left` | `planted_or_placed, held` | {{C1}} across the slope; {{C2}} down the slope | 0 | 0 |
| S2 | 6.0s | `single_focus` | `{{C1}}` | `reverse` | `drawn` | off-frame toward {{C2}} down the slope | 1 | 0 |
| S3 | 8.0s | `single_focus` | `{{C2}}` | `front` | `held` | off-frame toward {{C1}} up the slope | 1 | 0 |
| S4 | 8.0s | `single_focus` | `{{C1}}` | `reverse` | `held` | off-frame down the slope toward the Tang array | 1 | 0 |
| S5 | 8.0s | `single_focus` | `{{C2}}` | `front→right` | `planted_or_placed` | off-frame down the slope toward the enemy horse | 2 | 0 |
| S6 | 8.0s | `establishing_wide` | `the two charging armies` | `left→right` | `drawn, drawn` | off-frame toward the oncoming horse ranks; off-frame toward the charging Tang line | 0 | 0 |
| S7 | 6.0s | `dynamic_orbit` | `{{C2}} and {{C1}}` | `right→front` | `held, held` | {{C1}} on the black horse; {{C2}} on foot | 0 | 0 |
| S8 | 9.0s | `flank_axis_two_shot` | `{{C2}} and {{C1}}` | `front` | `held, drawn` | {{C1}} above him in the saddle; {{C2}} braced below him | 0 | 0 |
