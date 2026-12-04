/** @vitest-environment jsdom */
/**
 * What the export dialog says about a refusal — shared by the dashboard drawer
 * and the studio, so both point at the same place in the card and offer the
 * same way past it (or, for a credential, none).
 */
import { expect, it } from 'vitest';

import { exportReview } from '../shared/export-review.js';

const nameHit = {
  surface: "the user's name", excerpt: 'Grant', hard: true, overridable: true,
  where: [{ field: 'blocks/slow-burn/BLOCK.md', line: 80,
    before: '…she is theirs. This one is never yours to ', match: 'grant', after: ' alone.' }],
};

it('points at the field and line, and marks the match inside its own words', () => {
  const review = exportReview({ code: 'review_required', overlaps: [nameHit] });
  const [item] = review.items;
  expect(item.querySelector('code').textContent).toBe("Matches the user's name");
  expect(item.querySelector('.review-field').textContent).toBe('blocks/slow-burn/BLOCK.md · line 80');
  expect(item.querySelector('.review-context').textContent)
    .toBe('…she is theirs. This one is never yours to grant alone.');
  expect(item.querySelector('mark').textContent).toBe('grant');
  expect(review.canOverride).toBe(true);
  expect(review.title).toBe('Check these before you share her');
  expect(review.confirm).toBe('Not a leak — export anyway');
});

it('renders card text as text, never as markup', () => {
  const hostile = { ...nameHit, where: [{ field: 'description', line: 1,
    before: '<img src=x onerror=alert(1)>', match: '<b>Grant</b>', after: '<script>x</script>' }] };
  const [item] = exportReview({ code: 'review_required', overlaps: [hostile] }).items;
  expect(item.querySelector('img, b, script')).toBeNull();
  expect(item.querySelector('mark').textContent).toBe('<b>Grant</b>');
});

it('keeps the soul-overlap wording when nothing hard is in the list', () => {
  const review = exportReview({ code: 'review_required',
    overlaps: [{ surface: 'vault/soul/USER.md', excerpt: 'takes his coffee black', hard: false }] });
  expect(review.title).toBe('Passages she learned from you');
  expect(review.confirm).toBe("I've read them — export");
  expect(review.items[0].textContent).toContain('…takes his coffee black…');
});

it('shows where a credential is but offers no way past it', () => {
  const review = exportReview({ code: 'leak', overlaps: [{
    surface: 'the OPENROUTER_API_KEY credential', excerpt: '[redacted]', hard: true, overridable: false,
    where: [{ field: 'soul/NOTES.md', line: 3, before: 'key ', match: '[redacted]', after: ' pasted' }] }] });
  expect(review.canOverride).toBe(false);
  expect(review.title).toBe('A secret is in her card');
  expect(review.items[0].querySelector('.review-field').textContent).toBe('soul/NOTES.md · line 3');
});
