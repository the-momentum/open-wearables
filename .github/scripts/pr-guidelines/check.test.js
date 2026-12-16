'use strict';

// Run: node --test .github/scripts/pr-guidelines/

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { describe, it } = require('node:test');

const {
  MARKER,
  buildComment,
  buildPassComment,
  checkTemplate,
  findIssueRefs,
  normalizeBody,
  parseTemplate,
} = require('./check');

const TEMPLATE = [
  '<!--',
  'Intro for contributors.',
  '## Not a heading, it is inside a comment',
  '-->',
  '',
  '## What does this change?',
  '',
  '<!-- A sentence or two. -->',
  '',
  '## Why?',
  '',
  '<!-- What problem does this solve? -->',
  '',
  'Closes #',
  '',
  '## How did you test this?',
  '',
  '<!-- Be concrete. -->',
  '',
  '## AI usage',
  '',
  '<!-- Which tools and models you used. -->',
  '',
].join('\n');

describe('normalizeBody', () => {
  it('turns CRLF into LF', () => {
    assert.equal(normalizeBody('## Why?\r\nBecause.\r\n'), '## Why?\nBecause.\n');
  });

  it('removes HTML comments that start a line, including multi-line ones', () => {
    assert.equal(normalizeBody('<!-- one -->\nb\n  <!--\ntwo\n-->c'), '\nb\nc');
  });

  it('keeps a <!-- that GitHub shows as text, like one in inline code', () => {
    const body = 'Strips the `<!--` hint.\n## Why?\nBecause.';

    assert.equal(normalizeBody(body), body);
  });

  it('drops a byte order mark', () => {
    assert.equal(normalizeBody('\uFEFF## Why?\nBecause.'), '## Why?\nBecause.');
  });

  it('removes an unclosed HTML comment to the end', () => {
    assert.equal(normalizeBody('text\n<!-- never closed\n## AI usage\nNone'), 'text\n');
  });

  it("removes CodeRabbit's auto-generated release notes block", () => {
    const body = [
      '## AI usage',
      'None',
      '',
      '<!-- This is an auto-generated comment: release notes by coderabbit.ai -->',
      '<!-- coderabbit-ai-generated:v1 -->',
      '',
      '## Summary by CodeRabbit',
      '',
      '* **Bug Fixes**',
      '<!-- end of auto-generated comment: release notes by coderabbit.ai -->',
      'after',
    ].join('\n');

    assert.equal(normalizeBody(body), '## AI usage\nNone\n\n\nafter');
  });

  it('removes the CodeRabbit block from a CRLF body whose end marker has LF endings', () => {
    const body =
      'None\r\n<!-- This is an auto-generated comment: release notes by coderabbit.ai -->\r\n' +
      '## Summary by CodeRabbit\r\n* x\n<!-- end of auto-generated comment: release notes by coderabbit.ai -->\nafter';

    assert.equal(normalizeBody(body), 'None\n\nafter');
  });

  it('removes a "Summary by CodeRabbit" section left without markers', () => {
    assert.equal(normalizeBody('## AI usage\nNone\n## Summary by CodeRabbit\n* stuff\n'), '## AI usage\nNone\n');
  });

  it('treats a missing body as empty', () => {
    assert.equal(normalizeBody(null), '');
  });
});

describe('parseTemplate', () => {
  it('returns the ## headings in order, ignoring headings inside comments', () => {
    const headings = parseTemplate(TEMPLATE).map((section) => section.heading);

    assert.deepEqual(headings, ['What does this change?', 'Why?', 'How did you test this?', 'AI usage']);
  });

  it('collects the text lines under a heading as placeholders', () => {
    const why = parseTemplate(TEMPLATE).find((section) => section.heading === 'Why?');

    assert.deepEqual(why.placeholders, ['closes #']);
  });

  it('reads a CRLF template', () => {
    const headings = parseTemplate(TEMPLATE.replace(/\n/g, '\r\n')).map((section) => section.heading);

    assert.deepEqual(headings, ['What does this change?', 'Why?', 'How did you test this?', 'AI usage']);
  });
});

describe('checkTemplate', () => {
  const template = parseTemplate(TEMPLATE);
  const check = (body) => checkTemplate(normalizeBody(body), template);
  const FILLED = [
    '## What does this change?',
    'Stores the zone offset.',
    '## Why?',
    'Daily totals land on the wrong day.',
    '',
    'Closes #1712',
    '## How did you test this?',
    'Imported an export.xml and compared the totals.',
    '## AI usage',
    'None',
  ].join('\n');

  it('passes a filled-in template', () => {
    assert.deepEqual(check(FILLED), { missing: [], empty: [] });
  });

  it('reports every template heading a body with its own headings is missing', () => {
    const body = '## Summary\nAdds LTE models.\n## Test plan\n- [x] unit tests';

    assert.deepEqual(check(body), {
      missing: ['What does this change?', 'Why?', 'How did you test this?', 'AI usage'],
      empty: [],
    });
  });

  it('reports a heading with only template hints under it as empty', () => {
    const body = FILLED.replace('None', '<!-- Which tools and models you used. -->');

    assert.deepEqual(check(body), { missing: [], empty: ['AI usage'] });
  });

  it('reports a heading with only the template placeholder line as empty', () => {
    const body = FILLED.replace('Daily totals land on the wrong day.\n', '').replace('Closes #1712', 'Closes #');

    assert.deepEqual(check(body), { missing: [], empty: ['Why?'] });
  });

  it('does not count issue numbers added to the placeholder line as an answer', () => {
    const body = FILLED.replace('Daily totals land on the wrong day.\n', '').replace('Closes #1712', 'Closes #12, #13');

    assert.deepEqual(check(body), { missing: [], empty: ['Why?'] });
  });

  it('counts ### sub-sections as content', () => {
    const body = FILLED.replace('Imported an export.xml and compared the totals.', '### Before\n200 steps');

    assert.deepEqual(check(body), { missing: [], empty: [] });
  });

  for (const [heading, variant] of [
    ['How did you test this?', '##   how did you TEST this?  '],
    ['What does this change?', '## What does this change'],
    ['AI usage', '## AI usage:'],
    ['Why?', '## **Why?**'],
    ['How did you test this?', '   ## How did you test this?'],
  ]) {
    it(`matches "${variant}" to the template heading "${heading}"`, () => {
      assert.deepEqual(check(FILLED.replace(`## ${heading}`, variant)), { missing: [], empty: [] });
    });
  }

  for (const line of [
    'Relates to #12',
    'Fixes #12',
    '- Closes: #12.',
    'Related issue: #12',
    'Closes https://github.com/the-momentum/open-wearables/issues/12',
  ]) {
    it(`does not count "${line}" alone as an answer`, () => {
      const body = FILLED.replace('Daily totals land on the wrong day.\n', '').replace('Closes #1712', line);

      assert.deepEqual(check(body), { missing: [], empty: ['Why?'] });
    });
  }

  it('allows extra sections and text before the first heading', () => {
    const body = `Intro the contributor wrote.\n\n${FILLED}\n## Notes\nAnything else.`;

    assert.deepEqual(check(body), { missing: [], empty: [] });
  });

  it('reads headings and placeholders from a CRLF body', () => {
    assert.deepEqual(check(FILLED.replace(/\n/g, '\r\n')), { missing: [], empty: [] });
  });

  it('passes a body answering every heading of the real PR template', () => {
    const real = parseTemplate(fs.readFileSync(path.join(__dirname, '../../PULL_REQUEST_TEMPLATE.md'), 'utf8'));
    const body = real.map(({ heading }) => `## ${heading}\n\nAn answer.`).join('\n\n');

    assert.ok(real.length > 0);
    assert.deepEqual(checkTemplate(normalizeBody(body), real), { missing: [], empty: [] });
  });
});

describe('findIssueRefs', () => {
  const repo = { owner: 'the-momentum', repo: 'open-wearables' };
  const ref = (number, name = 'open-wearables') => ({ owner: 'the-momentum', repo: name, number });

  it('reads #N as an issue of this repository', () => {
    assert.deepEqual(findIssueRefs('Closes #12', repo), [ref(12)]);
  });

  it('reads owner/repo#N', () => {
    assert.deepEqual(findIssueRefs('Fixes the-momentum/open-wearables-ios-sdk#5', repo), [ref(5, 'open-wearables-ios-sdk')]);
  });

  it("ignores issues outside this repository's owner", () => {
    const body = 'Like fastapi/fastapi#5 and https://github.com/fastapi/fastapi/issues/6';

    assert.deepEqual(findIssueRefs(body, repo), []);
  });

  it('reads issue URLs of other repositories of the same owner', () => {
    const body = 'See https://github.com/the-momentum/open-wearables-android-sdk/issues/7.';

    assert.deepEqual(findIssueRefs(body, repo), [ref(7, 'open-wearables-android-sdk')]);
  });

  it('returns each issue once', () => {
    const body = 'Closes [#12](https://github.com/the-momentum/open-wearables/issues/12), the-momentum/Open-Wearables#12, #12';

    assert.deepEqual(findIssueRefs(body, repo), [ref(12)]);
  });

  it('ignores pull request URLs, URL fragments, file anchors and HTML entities', () => {
    const body = [
      'https://github.com/the-momentum/open-wearables/pull/7',
      'https://example.com/page#42 and https://github.com/the-momentum/open-wearables/blob/main/x.py#L3',
      'contributing/pull-requests.md#showing-that-it-works',
      'temperature &#176; and C#9',
    ].join('\n');

    assert.deepEqual(findIssueRefs(body, repo), []);
  });
});

describe('buildComment', () => {
  const repo = { repoUrl: 'https://github.com/the-momentum/open-wearables', branch: 'main' };
  const ok = { hasIssue: true, missing: [], empty: [] };

  it('starts with the marker run.js finds the comment by', () => {
    assert.ok(buildComment({ ...ok, hasIssue: false }, repo).startsWith(MARKER));
    assert.ok(buildPassComment(repo).startsWith(MARKER));
  });

  it('asks for a linked issue only when there is none', () => {
    const withoutIssue = buildComment({ ...ok, hasIssue: false }, repo);
    const withIssue = buildComment({ ...ok, missing: ['AI usage'] }, repo);

    assert.match(withoutIssue, /Link the issue this PR solves/);
    assert.match(withoutIssue, /\(https:\/\/github\.com\/the-momentum\/open-wearables\/issues\/new\/choose\)/);
    assert.doesNotMatch(withIssue, /Link the issue/);
  });

  it('lists missing and empty template headings by name', () => {
    const comment = buildComment({ hasIssue: true, missing: ['How did you test this?'], empty: ['AI usage'] }, repo);

    assert.match(comment, /^  - `## How did you test this\?` is missing$/m);
    assert.match(comment, /^  - `## AI usage` is empty$/m);
  });

  it('explains that hidden comments do not count when a heading is empty', () => {
    const empty = buildComment({ hasIssue: true, missing: [], empty: ['AI usage'] }, repo);
    const missing = buildComment({ hasIssue: true, missing: ['AI usage'], empty: [] }, repo);

    assert.match(empty, /inside `<!-- -->` is hidden/);
    assert.doesNotMatch(missing, /hidden/);
  });

  it('leaves the template out when it is filled in', () => {
    assert.doesNotMatch(buildComment({ ...ok, hasIssue: false }, repo), /PR template/);
  });

  it('links the guidelines on the given branch', () => {
    const comment = buildComment({ hasIssue: false, missing: ['Why?'], empty: [] }, repo);

    assert.match(comment, /\(https:\/\/github\.com\/the-momentum\/open-wearables\/blob\/main\/CONTRIBUTING\.md\)/);
    assert.match(comment, /blob\/main\/contributing\/pull-requests\.md#linking-issues\)/);
    assert.match(comment, /blob\/main\/contributing\/pull-requests\.md#filling-in-the-pr-template\)/);
  });
});
