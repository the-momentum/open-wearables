'use strict';

// Pure functions behind the PR guidelines check (.github/workflows/pr-guidelines.yml).
// No I/O here: run.js reads the template, calls the GitHub API and posts the comment.

const CODERABBIT_BLOCK =
  /<!-- This is an auto-generated comment: release notes by coderabbit\.ai -->[\s\S]*?(?:<!-- end of auto-generated comment: release notes by coderabbit\.ai -->|$)/g;
// An HTML comment or a fenced code block that starts a line, either running to the end when
// unclosed. One pattern, so whichever starts first wins, as on GitHub: "<!--" in code is text.
// Template hints and CodeRabbit markers always start a line; a "<!--" in inline code doesn't.
// A fence closes with the same character, at least as many, and nothing else on the line. A
// backtick fence has no backtick after it (```npm test``` is inline code). (?!`) and (?!~) take
// the whole run as the fence, so it can't backtrack into the info string. A fence may open
// on a list item's own line ("1. ```bash"). List items aren't tracked otherwise, so an
// unclosed fence inside one also runs to the end.
const COMMENT_OR_FENCE =
  /^ {0,3}(?:<!--[\s\S]*?(?:-->|(?![\s\S]))|(?:(?:[-*+]|\d{1,9}[.)])[ \t]+)?(?:(`{3,})(?!`)[^`\n]*$[\s\S]*?(?:\n {0,3}\1`*[ \t]*$|(?![\s\S]))|(~{3,})(?!~)[^\n]*$[\s\S]*?(?:\n {0,3}\2~*[ \t]*$|(?![\s\S]))))/gm;
const H2 = /^ {0,3}##[ \t](.*)$/;
const LETTER_OR_DIGIT = /[\p{L}\p{N}]/u;
// A line that only links issues ("Fixes #", "- Relates to: #."), as placeholderKey leaves it.
const ISSUE_LINK_ONLY =
  /^(?:[-*+] )?(?:(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?|relate[sd] to|related issues?|part of|refs?|see) ?:? ?)?#\.?$/;
const ISSUE_URL = /https?:\/\/github\.com\/([\w.-]+)\/([\w.-]+)\/issues\/(\d+)/gi;
const ANY_URL = /https?:\/\/\S+/gi;
// [#12](url) and [owner/repo#12](url) -> their text. Images and other links stay: they answer.
const ISSUE_LINK = /(?<!!)\[((?:[\w.-]+\/[\w.-]+)?#\d+)\]\([^()\n]*\)/g;
const REPO_REF = /(?<![\w./-])([\w.-]+)\/([\w.-]+)#(\d+)\b/g;
const BARE_REF = /(?<![\w&#/])#(\d+)\b/g;

// The description as a reader sees it: LF line endings, no HTML comments (template hints) and
// no release notes that CodeRabbit appends. Code blocks stay, indented past the three spaces a
// heading may have, so a "## " line inside one doesn't start a section, and without the
// language tag, so an empty block isn't an answer.
function normalizeBody(body) {
  return (body || '')
    .replace(/^\uFEFF/, '')
    .replace(/\r\n?/g, '\n')
    .replace(CODERABBIT_BLOCK, '')
    .replace(COMMENT_OR_FENCE, (match, backticks, tildes) =>
      backticks || tildes ? match.replace(/^([^`~\n]*[`~]+).*/, '$1').replace(/^/gm, '    ') : '',
    );
}

// "AI usage", "AI usage:" and "**AI usage**" are the same heading.
function headingKey(heading) {
  return heading
    .toLowerCase()
    .replace(/[^\p{L}\p{N}]+/gu, ' ')
    .trim();
}

// The ## sections of normalized markdown, with the non-empty lines under each heading.
// ### and deeper headings are content of the enclosing section.
function parseSections(markdown) {
  const sections = [];
  let current = null;
  for (const line of markdown.split('\n')) {
    const heading = line.match(H2);
    if (heading) {
      current = { heading: heading[1].trim(), lines: [] };
      sections.push(current);
    } else if (current && line.trim()) {
      current.lines.push(line);
    }
  }
  return sections;
}

// The headings a PR description must keep. Lines the template has under a heading (like
// "Closes #") are placeholders: leaving them as they are doesn't answer the heading.
function parseTemplate(template) {
  return parseSections(normalizeBody(template)).map(({ heading, lines }) => ({
    heading,
    placeholders: lines.map(placeholderKey),
  }));
}

// Lines compare case- and whitespace-insensitively, and without issue numbers: "Closes #12, #13",
// "Closes [#12](…/issues/12)" and "Closes #" are the same placeholder line.
function placeholderKey(line) {
  return line
    .trim()
    .replace(/\s+/g, ' ')
    .toLowerCase()
    .replace(ISSUE_LINK, '$1')
    .replace(ISSUE_URL, '#')
    .replace(REPO_REF, '#')
    .replace(BARE_REF, '#')
    .replace(/#(?: ?(?:,|&|and)? ?#)+/g, '#');
}

// Which template headings the normalized body lacks, and which it has with nothing written
// under them but template placeholders, issue links or lines without a letter or digit.
function checkTemplate(body, template) {
  const sections = parseSections(body);
  const missing = [];
  const empty = [];
  for (const { heading, placeholders } of template) {
    const key = headingKey(heading);
    const matching = sections.filter((section) => headingKey(section.heading) === key);
    if (matching.length === 0) {
      missing.push(heading);
      continue;
    }
    const isAnswer = (line) => {
      const lineKey = placeholderKey(line);
      return LETTER_OR_DIGIT.test(lineKey) && !placeholders.includes(lineKey) && !ISSUE_LINK_ONLY.test(lineKey);
    };
    const answered = matching.flatMap((section) => section.lines).some(isAnswer);
    if (!answered) {
      empty.push(heading);
    }
  }
  return { missing, empty };
}

// Issues the normalized body points at: #N (this repository), owner/repo#N and issue URLs in
// repositories of the same owner (the SDKs), each once. They can still be pull requests:
// run.js asks the API.
function findIssueRefs(body, { owner, repo }) {
  const refs = new Map();
  const add = (refOwner, refRepo, number) => {
    const key = `${refOwner}/${refRepo}#${number}`.toLowerCase();
    if (refOwner.toLowerCase() === owner.toLowerCase() && !refs.has(key)) {
      refs.set(key, { owner: refOwner, repo: refRepo, number: Number(number) });
    }
  };
  for (const [, refOwner, refRepo, number] of body.matchAll(ISSUE_URL)) {
    add(refOwner, refRepo, number);
  }
  const withoutUrls = body.replace(ANY_URL, ' ');
  for (const [, refOwner, refRepo, number] of withoutUrls.matchAll(REPO_REF)) {
    add(refOwner, refRepo, number);
  }
  for (const [, number] of withoutUrls.replace(REPO_REF, ' ').matchAll(BARE_REF)) {
    add(owner, repo, number);
  }
  return [...refs.values()];
}

const MARKER = '<!-- pr-guidelines-check -->';

// The comment for a PR that breaks the guidelines. `missing` and `empty` come from checkTemplate.
function buildComment({ hasIssue, missing, empty }, repoUrl) {
  const guide = `${repoUrl}/blob/HEAD/contributing/pull-requests.md`;
  const lines = [
    MARKER,
    `Thanks for the PR! Before we review it, please fix the following so it follows our [contributing guidelines](${repoUrl}/blob/HEAD/CONTRIBUTING.md):`,
    '',
  ];
  if (!hasIssue) {
    lines.push(
      '- **Link the issue this PR solves.** We track all work through issues, so add `Closes #123` to the ' +
        "description (or `Relates to #123` if the PR doesn't fully resolve it). No issue yet? " +
        `[Open one](${repoUrl}/issues/new/choose) first. See [Linking Issues](${guide}#linking-issues).`,
    );
  }
  if (missing.length > 0 || empty.length > 0) {
    lines.push(
      `- **Fill in the PR template.** Keep its headings and answer each of them ([details](${guide}#filling-in-the-pr-template)):`,
      ...missing.map((heading) => `  - \`## ${heading}\` is missing`),
      ...empty.map((heading) => `  - \`## ${heading}\` has no answer`),
    );
    if (empty.length > 0) {
      lines.push("  - Hidden `<!-- -->` text and an issue link on its own don't count as an answer.");
    }
  }
  lines.push('', 'This comment updates when you edit the description.');
  return lines.join('\n');
}

// Replaces the comment once the PR follows the guidelines.
function buildPassComment(repoUrl) {
  return [
    MARKER,
    `Thanks! The description now follows our [contributing guidelines](${repoUrl}/blob/HEAD/CONTRIBUTING.md).`,
  ].join('\n');
}

module.exports = {
  MARKER,
  buildComment,
  buildPassComment,
  checkTemplate,
  findIssueRefs,
  normalizeBody,
  parseTemplate,
};
