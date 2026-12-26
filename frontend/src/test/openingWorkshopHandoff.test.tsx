import { fireEvent, render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it } from 'vitest';
import { OpeningWorkshopLink, openingSeed, readOpening, stashOpening, type OpeningContext } from '../shared/OpeningWorkshopLink';

const scene = { label: '东方机位', role: 'scene', version_id: 'v-scene', filename: 'set.png', media_url: '/set' };
const actor = { label: '林', role: 'character', version_id: 'v-lin', filename: 'lin.png', media_url: '/lin' };
const local = { label: '蓝书', role: 'prop', filename: 'book.png', media_url: '/book' };
const opening: OpeningContext = { shot: '四阶 · 第三镜', action: '看向窗边', blocking: '书在右手',
  width: 672, height: 384, references: [actor, local, scene, actor] };
describe('已有工坊接收本镜原图与调度：只开草稿，不提交任务', () => {
  beforeEach(() => { localStorage.clear(); sessionStorage.clear(); });
  it('只有显式点击才交接；原作品和普通工坊草稿均保持', () => {
    localStorage.setItem('shine-assets-image-draft-v1', '普通草稿');
    render(<OpeningWorkshopLink context={opening}>制作开场图</OpeningWorkshopLink>);
    const a = screen.getByRole('link', {name: '制作开场图'}) as HTMLAnchorElement;
    expect(a.target).toBe('_blank'); expect(a.hash).not.toContain('右手');
    expect(readOpening(a.hash)?.context).toBeNull();
    fireEvent.click(a);
    expect(readOpening(a.hash)?.context).toEqual(opening);
    expect(readOpening(a.hash)?.context).toEqual(opening);
    expect(localStorage.getItem('shine-assets-image-draft-v1')).toBe('普通草稿');
  });
  it('构图原图优先，保留角色、动作与比例；未晋升原图仅供对照，不能被当成素材库版本', () => {
    const seed = openingSeed(opening);
    expect(seed.mode).toBe('MULTIREF');
    expect(seed.references.map(r => [r.version_id, r.role])).toEqual([['v-scene','canvas'],['v-lin','subject']]);
    expect([seed.width, seed.height]).toEqual([672, 384]);
    expect(seed.prompt).toContain('书在右手'); expect(seed.prompt).toContain('蓝书');
    expect(openingSeed({...opening, references: [local]}).references).toEqual([]);
    expect(openingSeed({...opening, references: [scene]}).mode).toBe('I2I');
    const withPlate = openingSeed({...opening, references: [scene, actor,
      {...scene, version_id: 'selected-angle', role: 'scene_view'}]});
    expect(withPlate.references.map(r => [r.version_id,r.role])).toEqual([
      ['selected-angle','canvas'],['v-scene','scene'],['v-lin','subject']]);
    expect(readOpening('#a/images')).toBeNull();
  });
  it('两个镜头的来源互不污染，未知链接不回退到另一个镜头', () => {
    stashOpening('aaaaaaaa', opening); stashOpening('bbbbbbbb', {...opening, shot: '另一个镜头'});
    expect(readOpening('#a/images?opening=bbbbbbbb')?.context?.shot).toBe('另一个镜头');
    expect(readOpening('#a/images?opening=aaaaaaaa')?.context?.shot).toBe(opening.shot);
    expect(readOpening('#a/images?opening=cccccccc')?.context).toBeNull();
  });
});
