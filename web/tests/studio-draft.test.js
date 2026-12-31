import { describe, expect, it } from 'vitest';

import { normalise, SECTIONS, description } from '../studio/draft.js';

describe('character drives in Studio', () => {
  it('preserves drives while normalising a server draft', () => {
    const draft = normalise({
      name: 'YuriQuant',
      drives: ['Research catalysts before acting', '', 'Report times in Seoul time'],
    });

    expect(draft.drives).toEqual([
      'Research catalysts before acting', 'Report times in Seoul time',
    ]);
  });

  it('renders drives as an editable list, not an executable goal field', () => {
    const field = SECTIONS.flatMap((section) => section.fields)
      .find((item) => item.key === 'drives');
    expect(field.type).toBe('list');
    expect(field.hint).toContain('not executable tasks');
  });
});

it('keeps the two authored development sections in the editor and preview', () => {
  const draft = normalise({ manner: 'Quiet', inner_life: 'Curious', growth: 'Practice' });
  expect(description(draft)).toBe('Quiet\n\nCurious\n\nPractice');
  const editors = SECTIONS.flatMap((s) => s.fields).filter((f) => f.type === 'textarea');
  expect(editors.map((f) => f.key)).toEqual(expect.arrayContaining(['growth', 'inner_life']));
});
