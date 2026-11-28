# 《香积寺大战》文学审核（复跑 C · 单场成集 · 编译器 2.9.0）

- 场次：1 场；镜头：8 镜；计划总时长：66.5s（60±10s 窗内：是）；单镜 7.5–10.0s
- 时间窗：21 个，带 sfx 21 个，带 world_reaction 21 个
- 无对白镜：4 镜；其中无任何窗口音效的：无
- 内切：0 处，所在镜 无
- 高位/升降镜：[1, 6]
- 高潮（剧作 erupt 节拍 B[5, 6, 7] 所在镜 [5, 6, 7]）：26.5s，占 39.8%
- 分镜板告警：['EPIC_SCALE_UNDERSTATED', 'FOREGROUND_PARALLAX_CONTAMINATION']；剧作告警：['DRAMA_SCENE_UNDER_BUDGET']
- 窗口文本里的人声诱导词：['roaring']；music 字段非 none 的镜：无；尺度告警镜：[7, 8]

## 剧作分场

- 预算 60.0s / 剧作 27.91s / 地点 香积寺外旷野
  - 承接：狂风扫过黄土坡，黄尘里长矛如林、红旗翻卷，坡对面一片黑甲铁骑铺到天边，战马刨蹄嘶鸣。
  - 收尾：李嗣业与安守忠刀锋相抵僵在乱军中央，尘沙与旌旗在两人身后翻涌成遮天黄幕；李嗣业双脚扎在黄土里不退，安守忠的黑马前蹄扬起，四周万军仍在烟尘中对撞。
  - B1 [establishing|calm] 狂风卷着黄尘扫过开阔的黄土坡。坡下唐军盾阵与如林长矛一直排到地平线，千面红旗在风里翻卷；坡对面黑甲铁骑列成一片铁海，战马刨蹄、人立嘶鸣。阵前，李嗣业徒步而立，双手拄着长柄陌刀，刀刃斜指苍天；远处安守忠骑在一匹黑马上，横刀在手。
  - B2 [dialogue_exchange|probe] 安守忠在马背上把横刀向前一指，隔着黄土坡扬声喊话，黑马原地打转。李嗣业不答，向前迈出一步，陌刀刀尖在黄土上拖出一道痕。
      - 安守忠：李嗣业，唐军已乱，还不下马受降！
  - B3 [action|pressure] 李嗣业双手把陌刀举过肩，猛地向下插进黄土，刀身没入土中，刀杆在土里嗡嗡颤动，刀根迸起一圈尘。他双手仍压在刀柄上。
      - 李嗣业：今日之战，退一步者，斩！
  - B4 [reaction|turn_pause] 他身后数千盾手齐刷刷蹲下，盾墙锁成一道铁壁，甲叶铿锵。地平线上唐军战鼓擂动，千面红旗在狂风里翻卷成一片红色的浪。安守忠脸色一沉，扬起马鞭。
      - 安守忠：铁骑踏阵，碾碎他们！
  - B5 [action|erupt] 李嗣业双手握住插在土里的刀柄，怒吼一声，把陌刀从黄土中拔出，高高举过肩头，刀尖上的土屑飞落。
      - 李嗣业：陌刀在前，步随刀进。杀！
  - B6 [action|erupt] 号角撕裂长空。李嗣业大步冲出，身后万名唐军如潮水般涌下坡去；对面数千叛军铁骑同时启动，万马奔腾，蹄声如雷，卷起漫天黄尘，大地都在颤抖。两股洪流在旷野中央轰然对撞。
  - B7 [reveal|erupt] 刀锋劈进盾墙，长矛折断，战马嘶鸣着人立而起，烟尘吞没整条战线。李嗣业在乱军中抡起陌刀，当者披靡。一匹黑马直冲到他面前，马上正是安守忠，两人两刀相击，火星四溅。
  - B8 [transition_out|aftermath] 尘沙与旌旗在两人身后翻涌成一片遮天的黄幕。两把刀锋死死抵住，李嗣业双脚扎在黄土里不退，安守忠的黑马前蹄高高扬起，四周万军仍在烟尘里对撞。

## 逐镜

| 镜 | 时长 | 节拍 | 运镜/高度/视角 | 衔接 | 内切 | 台词 | sfx 窗 | world 窗 | 高潮 |
|---|---:|---|---|---|---:|---|---:|---:|---|
| 1 | 8.0 | 1 | crane/high_angle/front | cut | 0 | — | 2/2 | 2/2 |  |
| 2 | 8.0 | 2 | handheld/eye_level/front | cut | 0 | [1.6–5.8s] 安守忠：李嗣业，唐军已乱，还不下马受降！ | 3/3 | 3/3 |  |
| 3 | 7.5 | 3 | push_in/low_angle/front | cut | 0 | [2.6–6.0s] 李嗣业：今日之战，退一步者，斩！ | 3/3 | 3/3 |  |
| 4 | 9.0 | 4 | pan/eye_level/front | cut | 0 | [5.0–8.2s] 安守忠：铁骑踏阵，碾碎他们！ | 2/2 | 2/2 |  |
| 5 | 7.5 | 5 | push_in/low_angle/front | cut | 0 | [2.4–5.8s] 李嗣业：陌刀在前，步随刀进。杀！ | 3/3 | 3/3 | √ |
| 6 | 9.0 | 6 | track/high_angle/front | cut | 0 | — | 3/3 | 3/3 | √ |
| 7 | 10.0 | 7 | handheld/low_angle/front | cut | 0 | — | 3/3 | 3/3 | √ |
| 8 | 7.5 | 8 | pull_back/eye_level/front | last_frame | 0 | — | 2/2 | 2/2 |  |

## 逐镜窗口

### S01 8.0s · High crane wide over the gusting loess slope: on the left the Tang shield wall and a spear forest run to the horizon under a thousand whipping red banners, while across the gully a sea of black-armored cavalry stamps and rears. {{C2}} stands on foot before the Tang line with both hands on a planted long-handled modao; {{C1}} sits a black horse far right, sword held across.
- 环境景深：Foreground cracked loess and rushing dust; midground the Tang shield wall and spear forest under red banners; far background black cavalry ranks fading into dust to the horizon.
- 背景动态：Dust streams across the slope, red banners snap, warhorses stamp and rear in the black ranks.
- 环境声：None
  - [0.0–3.5s] 动作：{{C2}} stands before the Tang shield wall, both hands clamped on the planted modao hilt, weight sunk into his heels; dust streams past his boots as {{C1}} holds his black horse still across the gully.
      表情：{{C2}}'s forehead furrows in a single deep line, outer brows low, eyes narrowed to a fixed unbroken stare down the gully, nostrils flaring slightly on a slow controlled exhale; jaw set, lips pressed thin.｜机位：Crane begins slow rise and leftward drift, dust veiling the lower frame.
      联动：Red banners whip; far cavalry stamp and toss their heads.｜音效：Howling wind, distant snorts, banner crackle.
  - [3.5–8.0s] 动作：The crane carries up over the spear forest as {{C2}} shifts his grip once and settles, blade unmoving; {{C1}}'s horse wheels half a step in the black ranks.
      表情：{{C2}} blinks once, lashes slow, gaze lifting from the horse to the black ranks beyond; throat dips in a small swallow, chin lifting a fraction, mouth corners flattening into stillness.｜机位：Crane completes its drift and eases to a floating hold over both lines.
      联动：The black horse wheels half a step, dust curling off its hooves.｜音效：Wind, leather creak, hooves on loess.
### S02 8.0s · Two-shot across the gully: {{C1}} on the black horse jabs his sword forward and calls over the dust, the horse turning in place; {{C2}} gives no answer, stepping forward once so the modao tip drags a line through the loess.
- 环境景深：Foreground dust-blown loess; midground the two men facing off over the gully between the armies; background banners and packed ranks smeared by dust.
- 背景动态：Dust drifts between the lines, banners flap, horses shift and blow.
- 环境声：None
  - [0.0–1.6s] 动作：{{C1}} reins the black horse around in place and jabs his sword forward over the dust; {{C2}} does not raise his blade, only steps forward once, dragging the modao tip through loess.
      表情：{{C1}}'s inner brows lift, forehead creasing, upper eyelids retracting wide, nostrils pinched white with the inhale; his lips part, chin thrust out, then mouth opens for the call.｜机位：Handheld sway drifts gently right, settling on {{C1}}'s lifted sword arm.
      联动：Banners flap between the ranks; the horse turns, hooves scattering dust.｜音效：Wind gusts, hooves, steel rasping at the air.
  - [1.6–6.1s] 动作：{{C1}} calls across the gully with the sword held out level; {{C2}} keeps his eyes on him and walks one more slow step, scoring a fresh line in the loess with the dragging tip.
      表情：{{C1}}'s mouth shapes each word sharply, jaw driving, cheekbones tightening, brows arched high; {{C2}}'s lower lids tense, gaze never breaking, a single slow blink, then lips sealed hard.｜机位：Sway holds steady, tiny drift keeping both men in frame.
      联动：Black ranks answer with a low stir of stamped hooves and snapping banners.｜音效：Wind, leather creak, steel tip scraping loess.
  - [6.1–8.0s] 动作：{{C1}} draws the sword back and the horse steps down; {{C2}} halts, blade tip resting in the scored dust, torso squared to the gully.
      表情：{{C1}}'s jaw loosens after the last syllable, chest falling on the exhale, eyes still wide; {{C2}}'s nostrils widen on a slow inhale, lashes lowering a fraction, mouth a flat sealed line.｜机位：Handheld settles into stillness on the scored line between them.
      联动：Dust settles between the two lines; banners hang and snap again.｜音效：Wind, horse blowing, faint hoof scuff.
### S03 7.5s · {{C2}} swings the modao over his shoulder and drives it down into the loess; the shaft buries itself, quivers, and a ring of dust bursts from the blade root while both hands stay clamped on the hilt.
- 环境景深：Foreground the falling steel shaft and churned loess; midground {{C2}} braced over it; background the blurred Tang ranks and snapping red banners.
- 背景动态：Dust puffs and drifts, banners snap above the ranks behind.
- 环境声：None
  - [0.0–2.6s] 动作：{{C2}} swings the modao up off his shoulder and drives the shaft down into the loess; both hands stay clamped on the hilt as the steel buries and quivers, a ring of dust bursting from the blade root.
      表情：{{C2}}'s brows draw down hard, forehead furrowed deep, upper lids lifting wide and pupils fixed forward; nostrils flare on a sharp inhale, jaw clenched, then lips part to speak.｜机位：Slow low push-in begins as the blade strikes, gaining ground on his shoulders.
      联动：Dust bursts from the blade root; red banners snap above the Tang ranks.｜音效：Heavy steel impact into earth, dust puff, banners cracking.
  - [2.6–6.3s] 动作：{{C2}} leans over the buried blade, forearms rigid on the hilt, and holds the Tang line behind him with a level stare into the dust.
      表情：{{C2}}'s mouth chops out each syllable, jaw driving hard, cheekbones sharp with strain; lower lids tense to a glare, brows locked low, a vein standing at his temple.｜机位：Push-in settles and holds steady on his eyes through the line.
      联动：The Tang shield wall locks tighter behind him; banners strain in the wind.｜音效：Wind, shaft creaking in packed loess, distant armor clatter.
  - [6.3–7.5s] 动作：{{C2}}'s hands ease a fraction on the hilt but stay on it, dust drifting around his boots, eyes still on the enemy.
      表情：{{C2}}'s jaw releases after the last word, lips closing into a hard sealed line, a slow exhale through the nostrils; gaze holds unbroken, one deliberate blink, throat swallowing.｜机位：Gentle breathing hold, push-in relaxed to stillness.
      联动：Dust settles around the planted blade; the ranks stand silent.｜音效：Wind over loess, faint leather creak, settling grit.
### S04 9.0s · Behind {{C2}} thousands of shield men drop as one and the iron wall locks with a ring; war drums roll on the horizon and red banners surge like surf. {{C1}}'s face darkens; he jerks his whip up and screams the charge.
- 环境景深：Foreground spear tips and dust; midground the locking shield wall on the left and {{C1}} on the black horse at right; background the rebel cavalry sea and red banners to the horizon.
- 背景动态：Dust rolls across the field, banners surge, horses stamp in the rebel ranks.
- 环境声：None
  - [0.0–3.5s] 动作：{{C2}} stays braced behind the planted blade, shoulders squared, chin lifting slowly as the iron wall rings down behind him; his chest rises in one long slow breath.
      表情：Upper face still: forehead smooth, outer brows level; eyes fixed unblinking on the dust ahead, lower lids tight; lips sealed in a flat line, jaw muscle flexing once, throat swallowing.｜机位：Steady pan right, unhurried, carrying from the planted hilt toward the locking shield wall.
      联动：Drums roll on the horizon, red banners surge like surf.｜音效：Shields clashing down, armor clatter, drums.
  - [3.5–9.0s] 动作：{{C1}} hauls the black horse around, snaps the whip up over his head and drives the shout out across the plain, arm rigid at full extension.
      表情：Inner brows slam down into a deep vertical furrow; eyes narrow to hard slits with a sharp pupil flare; nostrils flare wide, cheekbones lifted; mouth torn open on the shout, cords taut in the neck, jaw snapping shut on the last syllable.｜机位：Pan settles and holds on the raised whip, small breath-hold through the final beat.
      联动：The black horse rears a little; cavalry behind lean forward.｜音效：Whip crack, horse snort, rising hooves.
### S05 7.5s · {{C2}} clamps both hands on the buried hilt, roars, and wrenches the modao out of the loess, lifting it overhead as clods of earth fall from the blade tip.
- 环境景深：Foreground falling clods of loess and the rising steel; midground {{C2}} heaving upward; background the blurred shield wall and red banners.
- 背景动态：Dust puffs from the torn earth, banners snap behind the wall.
- 环境声：None
  - [0.0–2.4s] 动作：{{C2}} clamps both palms on the buried hilt, drops his weight low over the loess and begins to heave, shoulders rolling forward.
      表情：Inner brows pull down and together, forehead ridging deep; eyes squeeze to a narrow slit, gaze pinned on the hilt; lips peel back off the teeth, breath hissing in through clenched jaw, throat tightening.｜机位：Fast low push-in begins, accelerating from the clamped hands toward the face.
      联动：Dust puffs from the torn earth, banners snap behind the wall.｜音效：Leather creak, grinding steel, breath hiss.
  - [2.4–6.1s] 动作：{{C2}} wrenches the modao free in one surge, steel tearing out of the loess, and drives it up overhead as clods of earth fall away from the tip.
      表情：Mouth wide on the roar, jaw dropped and cords standing in the neck; eyes wide and blazing under lowered brows, pupils fixed forward; nostrils flared, cheeks flushed, exhale blasting through the shout.｜机位：Push-in settles tight and holds on the eyes through the roar.
      联动：Shield wall behind him braces; rebel ranks stamp and shift.｜音效：Steel ripping from earth, falling clods, armor shift.
  - [6.1–7.5s] 动作：{{C2}} holds the blade high, chest heaving, dirt still pattering down around his feet.
      表情：Jaw releases slowly, lips closing on a hard exhale; brows stay low and set; eyes track forward unblinking; a single swallow moves down the throat, chin lifting.｜机位：Gentle hold with a faint breathing drift, no pull-back.
      联动：Banners snap behind the wall; dust settles around his boots.｜音效：Pattering dirt, distant drums, heavy breath.
### S06 9.0s · Horns tear the air. {{C2}} charges down the slope at the head of ten thousand Tang infantry pouring like a flood, while thousands of rebel horse launch at once; the two torrents smash together at the center of the plain and dust swallows the line.
- 环境景深：Foreground dust torn up by running feet; midground the Tang infantry flood and the rebel horse wall; far background thousands of ranks and banners vanishing into towering dust to the horizon.
- 背景动态：Dust rolls in sheets, banners rip, horses surge and crash, earth trembles.
- 环境声：None
  - [0.0–3.0s] 动作：{{C2}} breaks forward off the crest at a run, modao carried high, and the Tang ranks pour down the slope behind him in a widening flood.
      表情：Brows driven low, forehead furrowed; eyes narrowed hard on the plain, unblinking; jaw set, teeth closed, breath rushing out through the nose.｜机位：Track left winds up fast, matching the downhill surge.
      联动：Tang banners surge forward; dust boils off the slope.｜音效：Horns, thousands of running feet, roaring wind.
  - [3.0–6.0s] 动作：{{C2}} hurls himself into the closing gap as rebel horse launch from the far side, hooves tearing the plain, both lines driving at each other.
      表情：Mouth closed hard, jaw clenched, cords taut; eyes wide and locked forward; nostrils flared, cheeks reddened by the wind.｜机位：Track holds speed wide, sweeping across both charging lines.
      联动：The black horse ranks break into a gallop, dust exploding beneath them.｜音效：Thunder of hooves, harness ringing, horns.
  - [6.0–9.0s] 动作：The two torrents collide at the plain's center and the frame is swallowed by rolling dust; only spear tips and banner tops remain above the churn.
      表情：Barely visible through the dust: a set jaw, narrowed eyes and a hard forward glare before the wall of earth closes over the line.｜机位：Track decelerates into the dust wall and holds, letting the earth swallow the frame.
      联动：Dust swallows the whole line; banners vanish into the wall of earth.｜音效：Impact, splintering shafts
### S07 10.0s · Blades bite into shield rims, spears snap, horses scream and rear as dust swallows the whole line; {{C2}} swings the modao through the melee, clearing men, until a black horse bursts at him with {{C1}} in the saddle and their two blades crash in a spray of sparks.
- 环境景深：Foreground broken shields and churned loess; midground {{C2}} clearing a ring of men; background the two armies still colliding inside a wall of dust and torn banners.
- 背景动态：Dust bores through the line, horses rear, banners tumble and whip.
- 环境声：None
  - [0.0–3.5s] 动作：{{C2}} drives the modao down through a shield rim, shoulders rolling over the cut, boots skidding in churned loess as grit washes across his face.
      表情：Inner brows crushed low and knotted, forehead furrowed deep, lids narrowed to slits against flying dust without a blink, nostrils flared wide on a hard exhale, lips peeled back off clenched teeth, jaw still clamped from the impact.｜机位：Handheld shake at full amplitude, jolting with each blade impact.
      联动：The front ranks buckle; dust swallows the whole line.｜音效：Steel on wood, snapping shafts
  - [3.5–7.0s] 动作：{{C2}} sweeps the blade in a low arc, clearing men out of the ring, forearm cords standing up, his gaze snapping from one falling body to the next.
      表情：Upper lip lifts in a hard sneer, outer brows pinching inward, pupils flicking fast between targets, breath punching out in short bursts through the nose, teeth still set, a single swallow pulling at his throat.｜机位：Shake eases to a tight tracking sway, following the sweep of the blade.
      联动：Men give ground; dust swirls after the blade.｜音效：Heavy steel sweeping air, armor clatter.
  - [7.0–10.0s] 动作：A black horse bursts out of the dust curtain with {{C1}} in the saddle; {{C2}} hauls his blade up edge-first and the two edges crash, sparks bursting between them.
      表情：His chin snaps up, arms jolted rigid at the bind, eyes wide and unblinking with pupils shrunk, brows shooting high then locking down, jaw dropped open a fraction on a sharp inhale before the teeth slam shut.｜机位：A fast jolt forward on the crash, then hold hard on his eyes.
      联动：Sparks spray; the horse's forelegs leave the ground.｜音效：Blade on blade, spark hiss, horse shriek.
### S08 7.5s · Dust and torn banners roll into a wall behind them; the two blades stay jammed edge to edge, {{C2}}'s feet rooted in the loess, {{C1}}'s black horse rearing with forelegs high, the armies still smashing together all around.
- 环境景深：Foreground the crossed blades and churned loess; midground the two locked figures; background the still-colliding armies under a sky-high wall of dust and shredded banners.
- 背景动态：Dust rolls in a curtain, banners stream sideways, horses plunge in the distance.
- 环境声：None
  - [0.0–3.5s] 动作：The blades stay jammed edge to edge; {{C2}} digs his heels into the loess, weight driving forward, both arms shaking under the press while the black horse paws above him.
      表情：Jaw clamped so the masseter ridges show, forehead furrowed in tight vertical lines, lids peeled wide and unblinking upward, nostrils pinched white on one strained inhale, mouth corners pulled flat.｜机位：Slow pull-back begins, drifting level away from the crossed blades.
      联动：Dust surges past them; the black horse paws the air.｜音效：Steel grinding, horse shriek, wind.
  - [3.5–7.5s] 动作：{{C2}} holds the bind as the horse rears higher, shoulders squared, not one step given, dust and banners rolling behind him while the armies keep smashing together.
      表情：Lids lower slightly, gaze locked upward without release, brows still knotted but settling, a slow exhale flattening his nostrils, lips pressed closed in the final breath, one deep swallow dropping his throat.｜机位：Pull-back settles into a wide hold, the dust wall closing the frame.
      联动：The armies still smash together behind the curtain of dust and banners.｜音效：Distant impacts, hooves, howling wind.

## 编译（服务端唯一裁决 + review_h3_prompt）

- 编译成功 8/8；被拒的镜：无
- 编译器版本：['shine-h3-compiler/2.9.0']；review_h3_prompt 告警合计 0，有告警的镜：无
- 诱导词：无；non_diegetic_music：['N/A']
- 无对白镜 [1, 6, 7, 8]；其中 overall_soundscape 带声场合同的：[1, 6, 7, 8]
