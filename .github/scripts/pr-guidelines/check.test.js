'use strict';

// Run: node --test .github/scripts/pr-guidelines/*.test.js

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { describe, it } = require('node:test');

const {
  buildComment,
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

  it('keeps a ``` inside a hidden comment from starting a code block', () => {
    assert.equal(normalizeBody('<!--\n```\n-->\n## Why?\nBecause.'), '\n## Why?\nBecause.');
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

  it('keeps a "Summary by CodeRabbit" heading without the markers, like any other section', () => {
    const body = '## Summary by CodeRabbit\n* stuff\n## Why?\nBecause.';

    assert.equal(normalizeBody(body), body);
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

  // A fenced block is literal: "## " and "<!--" inside it are not headings or comments.
  for (const [name, evidence] of [
    ['a ## line', '```\n## Result\n200 steps\n```'],
    ['an unclosed <!--', '```html\n<!-- unclosed fixture\n```'],
    ['~~~ fences', '~~~\n## Result\n200 steps\n~~~'],
    ['backticks in its ~~~ info string', '~~~ `js`\n## Result\n200 steps\n~~~'],
    ['a shorter fence inside', '````\n```\n## Result\n```\n````'],
    ['a fence line with text after it', '```\n``` x\n## Result\n```'],
    ['a ``` line followed by ~', '```\nlog\n```~\n## Result\n```'],
    ['an indented opening ```', '  ```text\nlog\n```'],
    ['an indented opening ~~~', '  ~~~text\nlog\n~~~'],
    ['its opening fence on a numbered item', '1. ```bash\n   uv run pytest\n   ```'],
    ['its opening fence on a bullet', '- ```\n  ## Result\n  ```'],
  ]) {
    it(`reads a code block with ${name} as an answer`, () => {
      const body = FILLED.replace('Imported an export.xml and compared the totals.', evidence);

      assert.deepEqual(check(body), { missing: [], empty: [] });
    });
  }

  it('runs an unclosed code block to the end, as GitHub renders it', () => {
    const body = FILLED.replace('Imported an export.xml and compared the totals.', '```\nlog');

    assert.deepEqual(check(body), { missing: ['AI usage'], empty: [] });
  });

  for (const block of ['```\n```', '```bash\n```']) {
    it(`does not count an empty code block (${JSON.stringify(block)}) as an answer`, () => {
      const body = FILLED.replace('Imported an export.xml and compared the totals.', block);

      assert.deepEqual(check(body), { missing: [], empty: ['How did you test this?'] });
    });
  }

  it('reads ```npm test``` on one line as inline code, not the start of a block', () => {
    const body = FILLED.replace('Imported an export.xml and compared the totals.', '```npm test``` passes.');

    assert.deepEqual(check(body), { missing: [], empty: [] });
  });

  for (const image of ['![](https://example.com/after.png)', '![#12](https://example.com/after.png)']) {
    it(`counts an image (${image}) as an answer`, () => {
      const body = FILLED.replace('Imported an export.xml and compared the totals.', image);

      assert.deepEqual(check(body), { missing: [], empty: [] });
    });
  }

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

  // The template placeholder as it is or with issue numbers, lines that only link an issue,
  // and lines without a letter or digit.
  for (const line of [
    'Closes #',
    'Closes #12, #13',
    'Relates to #12',
    'Fixes #12',
    '- Closes: #12.',
    'Related issue: #12',
    'Closes https://github.com/the-momentum/open-wearables/issues/12',
    'Closes [#12](https://github.com/the-momentum/open-wearables/issues/12)',
    '---',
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
  const repoUrl = 'https://github.com/the-momentum/open-wearables';
  const ok = { hasIssue: true, missing: [], empty: [] };

  it('asks for a linked issue only when there is none', () => {
    const withoutIssue = buildComment({ ...ok, hasIssue: false }, repoUrl);
    const withIssue = buildComment({ ...ok, missing: ['AI usage'] }, repoUrl);

    assert.match(withoutIssue, /Link the issue this PR solves/);
    assert.match(withoutIssue, /\(https:\/\/github\.com\/the-momentum\/open-wearables\/issues\/new\/choose\)/);
    assert.doesNotMatch(withIssue, /Link the issue/);
  });

  it('lists missing and empty template headings by name', () => {
    const comment = buildComment({ hasIssue: true, missing: ['How did you test this?'], empty: ['AI usage'] }, repoUrl);

    assert.match(comment, /^  - `## How did you test this\?` is missing$/m);
    assert.match(comment, /^  - `## AI usage` has no answer$/m);
  });

  it("explains what doesn't count as an answer when a heading has none", () => {
    const empty = buildComment({ hasIssue: true, missing: [], empty: ['AI usage'] }, repoUrl);
    const missing = buildComment({ hasIssue: true, missing: ['AI usage'], empty: [] }, repoUrl);

    assert.match(empty, /Hidden `<!-- -->` text and an issue link on its own/);
    assert.doesNotMatch(missing, /Hidden/);
  });

  it('leaves the template out when it is filled in', () => {
    assert.doesNotMatch(buildComment({ ...ok, hasIssue: false }, repoUrl), /PR template/);
  });
});
