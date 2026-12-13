import { useEffect, useState } from 'react';
import { MonitorCog, ShieldCheck, Sparkles, Type } from 'lucide-react';
import { CloudDivider } from './ornaments/GuofengOrnaments';
import { ThemeArchGrid } from './ornaments/ThemeSwitcher';

const FONT_STEPS = [
  { key: 'small', text: '小', zoom: '0.92' },
  { key: 'standard', text: '标准', zoom: '1' },
  { key: 'large', text: '大', zoom: '1.12' },
];

export default function PreferencesPanel() {
  const [fontKey, setFontKey] = useState(() => {
    try {
      return window.localStorage.getItem('shine-font') ?? 'standard';
    } catch {
      return 'standard';
    }
  });

  useEffect(() => {
    const step = FONT_STEPS.find((item) => item.key === fontKey) ?? FONT_STEPS[1];
    document.documentElement.style.zoom = step.zoom;
    try {
      window.localStorage.setItem('shine-font', fontKey);
      window.localStorage.setItem('shine-font-zoom', step.zoom);
    } catch {
      // Blocked storage keeps the in-memory text size for this session.
    }
  }, [fontKey]);

  return (
    <section className="card section-card preferences-card" id="preferences">
      <div className="section-heading compact">
        <div>
          <div className="section-kicker">07 / PREFERENCES</div>
          <h2>显示与偏好</h2>
          <p>界面怎么看着舒服你说了算：国风主题与文字大小都保存在本机，下次打开自动生效。</p>
        </div>
        <div className="section-icon"><MonitorCog size={17} /></div>
      </div>
      <div className="pref-block">
        <h3><Sparkles size={13} /> 界面主题</h3>
        <p>六套温润浅绢国风外观，点击圆拱色卡立即切换，不需要保存或重启。</p>
        <ThemeArchGrid />
        <p className="theme-note">
          <ShieldCheck size={12} aria-hidden="true" />
          界面主题仅调整工作台外观，不影响作品导演风格、成片颜色与生成结果。
        </p>
      </div>
      <CloudDivider />
      <div className="pref-grid">
        <div className="pref-block">
          <h3><Type size={13} /> 文字大小</h3>
          <p>调整界面文字大小，立即生效。不会改变视频字幕或输出画面。</p>
          <div className="pref-options" role="group" aria-label="文字大小">
            {FONT_STEPS.map((step) => (
              <button type="button" key={step.key} aria-pressed={fontKey === step.key} className={`pref-option ${fontKey === step.key ? 'active' : ''}`} onClick={() => setFontKey(step.key)}>
                {step.text}
              </button>
            ))}
          </div>
        </div>
      </div>
    </section>
  );
}
