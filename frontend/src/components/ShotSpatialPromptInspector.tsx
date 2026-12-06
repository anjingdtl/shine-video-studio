/**
 * 只读俯视空间示意 + H3 Prompt Inspector（M3）。
 *
 * 严格遵循 AGENTS.md 三原则：
 * - 只从既有 SceneStage / ShotSpec / H3PromptCompiler 产物派生，不建立第二套空间数据。
 * - 只读呈现，不提供编辑或二次编译入口，不产生第二份提示词，不调用 LLM。
 * - 不制造虚假米数或数值坐标；空间图明确标注「非比例示意」，unknown 如实显示 unknown。
 */
import type { ShotInspection } from '../api';

const DISTANCE_LABELS: Record<string, string> = {
  adjacent: 'adjacent（相邻/触手可及）',
  close: 'close（近距）',
  medium: 'medium（中距）',
  far: 'far（远距）',
  very_far: 'very_far（极远）',
  unknown: 'unknown（未声明）',
};

const CONTACT_LABELS: Record<string, string> = {
  unengaged: '未接敌',
  closing: '逼近中',
  engaged: '已接敌',
  separated: '已脱离',
};

function shortHash(value: string | null | undefined): string {
  if (!value) return '—';
  return value.length > 16 ? `${value.slice(0, 16)}…` : value;
}

function SpatialSchematicSvg({ spatial }: { spatial: ShotInspection['spatial'] }) {
  const regions = spatial.regions ?? [];
  const formations = spatial.formations ?? [];
  const actors = spatial.actors ?? [];
  const movements = spatial.movements ?? [];
  const cameraIntent = spatial.camera_intent ?? {};

  const hasWorldNodes = regions.length > 0 || formations.length > 0 || actors.length > 0;
  if (!hasWorldNodes) {
    return (
      <p className="inspector-empty">
        本镜未声明场景区域、阵营或人物站位（纯空镜或未建世界快照）。
      </p>
    );
  }

  // Schematic non-proportional slot layout: evenly place declared regions horizontally,
  // or a single schematic stage box when only placements exist.
  const boxes = regions.length > 0
    ? regions.map((r) => ({ id: r.id, title: r.description || r.id }))
    : [{ id: '__stage__', title: '当前镜头示意区' }];

  const width = Math.max(460, boxes.length * 190 + 40);
  const height = 210;
  const colW = (width - 40) / boxes.length;

  const boxCenter = new Map<string, { x: number; y: number }>();
  boxes.forEach((box, idx) => {
    boxCenter.set(box.id, { x: 20 + idx * colW + colW / 2, y: 100 });
  });

  const formationCenter = new Map<string, { x: number; y: number }>();
  formations.forEach((f, idx) => {
    const anchor = boxCenter.get(f.region_id) ?? { x: 60 + idx * 140, y: 92 };
    formationCenter.set(f.id, { x: anchor.x, y: anchor.y - 12 });
  });

  // Collect unique gap edges between known formations/regions.
  const edges: Array<{ key: string; from: { x: number; y: number }; to: { x: number; y: number }; band: string; note: string }> = [];
  const seenEdge = new Set<string>();
  formations.forEach((f) => {
    const fromPt = formationCenter.get(f.id);
    if (!fromPt) return;
    (f.gaps ?? []).forEach((g) => {
      const toPt = formationCenter.get(g.target) ?? boxCenter.get(g.target);
      if (!toPt) return;
      const edgeKey = [f.id, g.target].sort().join('::');
      if (seenEdge.has(edgeKey)) return;
      seenEdge.add(edgeKey);
      edges.push({ key: edgeKey, from: fromPt, to: toPt, band: g.band || 'unknown', note: g.note || '' });
    });
  });

  const hasCameraInfo = Boolean(
    cameraIntent.camera_setup || cameraIntent.scene_angle || cameraIntent.move || cameraIntent.shot_size,
  );

  return (
    <div className="spatial-svg-wrap">
      <svg
        className="spatial-svg"
        viewBox={`0 0 ${width} ${height}`}
        role="img"
        aria-label="俯视空间示意（非比例示意）"
      >
        {/* Non-proportional schematic watermark */}
        <text x={width - 12} y={16} textAnchor="end" className="spatial-watermark">
          非比例示意 · 仅呈现相对区域与距离等级
        </text>

        {/* Region boxes */}
        {boxes.map((box, idx) => {
          const x = 20 + idx * colW + 6;
          const w = colW - 12;
          return (
            <g key={box.id}>
              <rect x={x} y={28} width={w} height={126} rx={10} className="spatial-region-box" />
              <text x={x + w / 2} y={46} textAnchor="middle" className="spatial-region-label">
                {box.title.slice(0, 24)}
              </text>
            </g>
          );
        })}

        {/* DistanceBand gap edges */}
        {edges.map((edge) => {
          const midX = (edge.from.x + edge.to.x) / 2;
          const midY = (edge.from.y + edge.to.y) / 2 - 14;
          return (
            <g key={edge.key}>
              <line
                x1={edge.from.x}
                y1={edge.from.y}
                x2={edge.to.x}
                y2={edge.to.y}
                className="spatial-gap-line"
                strokeDasharray={edge.band === 'unknown' ? '4 4' : undefined}
              />
              <text x={midX} y={midY} textAnchor="middle" className="spatial-gap-label">
                {edge.band}
              </text>
            </g>
          );
        })}

        {/* Formation pills */}
        {formations.map((f) => {
          const pt = formationCenter.get(f.id);
          if (!pt) return null;
          const contact = f.contact ? (CONTACT_LABELS[f.contact] ?? f.contact) : '';
          return (
            <g key={f.id}>
              <rect x={pt.x - 62} y={pt.y - 14} width={124} height={28} rx={6} className="spatial-formation-pill" />
              <text x={pt.x} y={pt.y + 4} textAnchor="middle" className="spatial-formation-text">
                {f.label.slice(0, 14)}{contact ? ` · ${contact}` : ''}
              </text>
            </g>
          );
        })}

        {/* Actors (visible vs off-screen world state) */}
        {actors.map((actor, idx) => {
          const regionPt = boxCenter.get(actor.region_id) ?? boxCenter.get('__stage__') ?? { x: 80 + idx * 90, y: 122 };
          const sameRegionIdx = actors
            .slice(0, idx)
            .filter((other) => (other.region_id || '__stage__') === (actor.region_id || '__stage__')).length;
          const ax = regionPt.x - 36 + sameRegionIdx * 72;
          const ay = 128;
          return (
            <g key={actor.character}>
              <circle
                cx={ax}
                cy={ay}
                r={10}
                className={actor.visible_in_shot ? 'spatial-actor-visible' : 'spatial-actor-offscreen'}
              />
              <text x={ax} y={ay + 22} textAnchor="middle" className="spatial-actor-label">
                {actor.character}{actor.visible_in_shot ? '' : ' (画外)'}
              </text>
            </g>
          );
        })}

        {/* Camera intent indicator (only when declared in ShotSpec.camera) */}
        {hasCameraInfo && (
          <g transform={`translate(${width / 2}, ${height - 16})`}>
            <text x={0} y={0} textAnchor="middle" className="spatial-camera-label">
              机位意图：{[cameraIntent.shot_size, cameraIntent.camera_setup, cameraIntent.scene_angle, cameraIntent.move]
                .filter(Boolean)
                .join(' · ')}
            </text>
          </g>
        )}
      </svg>

      {movements.length > 0 && (
        <div className="spatial-movements">
          <b>人物移动与状态变化（仅来自 blocking.state_changes）：</b>
          <ul>
            {movements.map((mv, idx) => (
              <li key={`${mv.subject}-${mv.start_s}-${idx}`}>
                <code>{mv.subject}</code>（{mv.start_s}s–{mv.end_s}s）：
                {mv.from_position || mv.to_position ? `${mv.from_position || '?'} → ${mv.to_position || '?'}` : '原地状态变化'}
                {mv.posture ? ` · 姿态 ${mv.posture}` : ''}
                {mv.facing ? ` · 朝向 ${mv.facing}` : ''}
                {mv.movement ? ` · ${mv.movement}` : ''}
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}

export function ShotSpatialPromptInspector({
  inspection,
  defaultOpen = false,
}: {
  inspection?: ShotInspection | null;
  defaultOpen?: boolean;
}) {
  if (!inspection) return null;

  const spatial = inspection.spatial;
  const visibility = inspection.visibility;
  const inspector = inspection.prompt_inspector;
  const visibleSubjects = visibility?.visible_subjects ?? [];
  const offscreenSpeakers = visibility?.offscreen_speakers ?? [];
  const subShots = spatial?.sub_shots ?? [];
  const regions = spatial?.regions ?? [];
  const formations = spatial?.formations ?? [];
  const actors = spatial?.actors ?? [];
  const landmarks = spatial?.landmarks ?? [];
  const references = inspector?.references ?? [];
  const hardFacts = inspector?.hard_facts ?? [];
  const softSuggestions = inspector?.soft_suggestions ?? [];
  const omittedFacts = inspector?.omitted_facts ?? [];
  const sections = inspector?.sections ?? {};

  return (
    <div className="shot-inspector-root" data-readonly="true">
      {/* 1. 只读俯视空间示意 */}
      <details className="editor-details shot-inspector-card" open={defaultOpen}>
        <summary>
          <span>俯视空间示意</span>
          <span className="inspector-badge">只读 · 非比例示意</span>
          <span className="inspector-badge">
            当前可见：{visibleSubjects.length > 0 ? visibleSubjects.join('、') : '空画面 []'}
          </span>
          {offscreenSpeakers.length > 0 && (
            <span className="inspector-badge warn">画外说话：{offscreenSpeakers.join('、')}</span>
          )}
        </summary>

        <div className="inspector-body">
          {spatial?.scale && <p className="inspector-meta-line"><b>世界尺度：</b>{spatial.scale}</p>}
          {landmarks.length > 0 && (
            <p className="inspector-meta-line"><b>固定地标：</b>{landmarks.join(' / ')}</p>
          )}

          {spatial && <SpatialSchematicSvg spatial={spatial} />}

          {/* Per-subshot visibility chips */}
          {subShots.length > 0 && (
            <div className="inspector-block">
              <b>子画面可见名单</b>
              <div className="inspector-chip-row">
                {subShots.map((sub) => (
                  <span key={`${sub.index}-${sub.start_s}`} className="inspector-chip">
                    [Shot {sub.index} @ {sub.start_s}s]：
                    {sub.visible_subjects.length > 0
                      ? sub.visible_subjects.join('、')
                      : sub.explicit_empty
                        ? '明确空画面 []'
                        : '无可见人物'}
                    {sub.inherited_legacy ? '（历史兼容继承）' : ''}
                  </span>
                ))}
              </div>
            </div>
          )}

          {/* Formations & DistanceBand table */}
          {formations.length > 0 && (
            <div className="inspector-block">
              <b>阵营、区域与世界距离</b>
              <ul className="inspector-list">
                {formations.map((f) => (
                  <li key={f.id}>
                    <b>{f.label}</b>（区域 <code>{f.region_id || 'unknown'}</code>
                    {f.facing ? ` · 朝向 ${f.facing}` : ''}
                    {f.contact ? ` · ${CONTACT_LABELS[f.contact] ?? f.contact}` : ''}）
                    {(f.gaps ?? []).length > 0 && (
                      <span>
                        {' '}— 距离：
                        {(f.gaps ?? []).map((g) => (
                          <code key={`${f.id}-${g.target}`} className="inspector-gap-code">
                            → {g.target}: {DISTANCE_LABELS[g.band] ?? g.band}
                            {g.note ? ` (${g.note})` : ''}
                          </code>
                        ))}
                      </span>
                    )}
                  </li>
                ))}
              </ul>
            </div>
          )}

          {/* Actors detail */}
          {actors.length > 0 && (
            <div className="inspector-block">
              <b>人物位置与朝向（画内 / 画外世界状态）</b>
              <ul className="inspector-list">
                {actors.map((a) => (
                  <li key={a.character}>
                    <b>{a.character}</b>
                    <span className={`inspector-badge ${a.visible_in_shot ? 'ok' : ''}`}>
                      {a.visible_in_shot ? '本镜入画' : '画外保留状态'}
                    </span>
                    {a.region_id ? <> · 区域 <code>{a.region_id}</code></> : null}
                    {a.position ? <> · 位置 {a.position}</> : null}
                    {a.posture ? <> · 姿态 {a.posture}</> : null}
                    {a.facing ? <> · 世界朝向 {a.facing}</> : null}
                    {a.gaze_target ? <> · 视线 {a.gaze_target}</> : null}
                    {a.zone ? <> · 画幅 {a.zone}</> : null}
                  </li>
                ))}
              </ul>
            </div>
          )}

          {regions.length > 0 && (
            <div className="inspector-block">
              <b>已定义区域</b>
              <div className="inspector-chip-row">
                {regions.map((r) => (
                  <span key={r.id} className="inspector-chip">
                    <code>{r.id}</code>{r.description ? `：${r.description}` : ''}
                  </span>
                ))}
              </div>
            </div>
          )}
        </div>
      </details>

      {/* 2. 只读 H3 Prompt Inspector */}
      {inspector && (
        <details className="editor-details shot-inspector-card" open={defaultOpen}>
          <summary>
            <span>H3 提示词检查器（Prompt Inspector）</span>
            <span className="inspector-badge">只读 · 不改写提示词</span>
            {inspector.compiler_version && (
              <span className="inspector-badge">{inspector.compiler_version}</span>
            )}
            {inspector.char_count > 0 && (
              <span className="inspector-badge">
                {inspector.char_count} 字符 · 约 {inspector.estimated_tokens} tokens
              </span>
            )}
          </summary>

          <div className="inspector-body">
            <div className="inspector-hash-row">
              <span>编译器版本：<code>{inspector.compiler_version ?? '—'}</code></span>
              <span title={inspector.prompt_sha256 ?? ''}>
                Prompt SHA-256：<code>{shortHash(inspector.prompt_sha256)}</code>
              </span>
              <span title={inspector.manifest_sha256 ?? ''}>
                Manifest SHA-256：<code>{shortHash(inspector.manifest_sha256)}</code>
              </span>
            </div>

            <div className="inspector-block">
              <b>可见名单与画外说话者</b>
              <div className="inspector-chip-row">
                <span className="inspector-chip">
                  画内可见：{visibleSubjects.length > 0 ? visibleSubjects.join('、') : '[]（空画面）'}
                </span>
                <span className="inspector-chip">
                  画外说话：{offscreenSpeakers.length > 0 ? offscreenSpeakers.join('、') : '无'}
                </span>
                {visibility?.narrator_present && <span className="inspector-chip">含旁白音轨</span>}
              </div>
            </div>

            {references.length > 0 && (
              <div className="inspector-block">
                <b>参考素材映射（{references.length}）</b>
                <ul className="inspector-list">
                  {references.map((ref) => (
                    <li key={`${ref.label}-${ref.asset_id}`}>
                      <code>{ref.label}</code> · {ref.entity_id || ref.role || ref.use_as} — {ref.purpose}
                      {ref.sha256 ? <>（<code>{ref.sha256.slice(0, 10)}</code>）</> : null}
                    </li>
                  ))}
                </ul>
              </div>
            )}

            <div className="inspector-columns">
              <div className="inspector-col">
                <b>硬事实（世界与物理约束 · {hardFacts.length}）</b>
                <ul className="inspector-list">
                  {hardFacts.map((item, idx) => (
                    <li key={`hard-${item.source_field}-${idx}`}>
                      <b>{item.label}：</b>{item.value}{' '}
                      <code className="inspector-source">{item.source_field}</code>
                    </li>
                  ))}
                </ul>
              </div>
              <div className="inspector-col">
                <b>软建议（摄影与表达意图 · {softSuggestions.length}）</b>
                {softSuggestions.length > 0 ? (
                  <ul className="inspector-list">
                    {softSuggestions.map((item, idx) => (
                      <li key={`soft-${item.source_field}-${idx}`}>
                        <b>{item.label}：</b>{item.value}{' '}
                        <code className="inspector-source">{item.source_field}</code>
                      </li>
                    ))}
                  </ul>
                ) : (
                  <p className="inspector-empty">未声明额外摄影建议。</p>
                )}
              </div>
            </div>

            {omittedFacts.length > 0 && (
              <div className="inspector-block">
                <b>本镜省略的非相关世界事实（{omittedFacts.length}）</b>
                <ul className="inspector-list">
                  {omittedFacts.map((item, idx) => (
                    <li key={`omit-${item.source_field}-${idx}`}>
                      <code className="inspector-source">{item.source_field}</code>：{item.reason}
                    </li>
                  ))}
                </ul>
              </div>
            )}

            {Object.keys(sections).length > 0 && (
              <div className="inspector-block">
                <b>H3PromptCompiler 最终官方分节（只读原样）</b>
                <ul className="spec-sections">
                  {Object.entries(sections).map(([name, text]) => (
                    <li key={name}>
                      <b>{name}</b>
                      <pre className="inspector-section-pre">{text}</pre>
                    </li>
                  ))}
                </ul>
              </div>
            )}
          </div>
        </details>
      )}
    </div>
  );
}

export default ShotSpatialPromptInspector;
