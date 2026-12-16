'use strict';

// Pure functions behind the PR guidelines check (.github/workflows/pr-guidelines.yml).
// No I/O here: run.js reads the template, calls the GitHub API and posts the comment.

const CODERABBIT_BLOCK =
  /<!-- This is an auto-generated comment: release notes by coderabbit\.ai -->[\s\S]*?(?:<!-- end of auto-generated comment: release notes by coderabbit\.ai -->|$)/g;
// Only comments that start a line: template hints and CodeRabbit markers always do, while a
// "<!--" inside inline code is text GitHub shows.
const HTML_COMMENT = /^ {0,3}<!--[\s\S]*?(?:-->|(?![\s\S]))/gm;
const CODERABBIT_SUMMARY = /^## Summary by CodeRabbit[ \t]*$[\s\S]*/m;
const H2 = /^ {0,3}##(?!#)[ \t]+(.+?)[ \t#]*$/;
// A line that only links issues ("Fixes #", "- Relates to: #."), after withoutIssueNumbers.
const ISSUE_LINK_ONLY =
  /^(?:[-*+] )?(?:(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?|relate[sd] to|related issues?|part of|refs?|see) ?:? ?)?#\.?$/;
const ISSUE_URL = /https?:\/\/github\.com\/([\w.-]+)\/([\w.-]+)\/issues\/(\d+)/gi;
const ANY_URL = /https?:\/\/\S+/gi;
const REPO_REF = /(?<![\w./-])([\w.-]+)\/([\w.-]+)#(\d+)\b/g;
const BARE_REF = /(?<![\w&#/])#(\d+)\b/g;

// Markdown as GitHub renders it: LF line endings, no HTML comments (template hints) and no
// release notes that CodeRabbit appends to the description.
function normalizeBody(body) {
  return (body || '')
    .replace(/^\uFEFF/, '')
    .replace(/\r\n?/g, '\n')
    .replace(CODERABBIT_BLOCK, '')
    .replace(HTML_COMMENT, '')
    .replace(CODERABBIT_SUMMARY, '');
}

// Text lines are compared case- and whitespace-insensitively.
function normalizeLine(line) {
  return line.trim().replace(/\s+/g, ' ').toLowerCase();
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
      current = { heading: heading[1], lines: [] };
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

// "Closes #12, #13" and "Closes #" are the same placeholder line.
function withoutIssueNumbers(line) {
  return line
    .replace(ISSUE_URL, '#')
    .replace(REPO_REF, '#')
    .replace(BARE_REF, '#')
    .replace(/#(?:\s*(?:,|&|and)?\s*#)+/gi, '#');
}

function placeholderKey(line) {
  return normalizeLine(withoutIssueNumbers(line));
}

// Which template headings the normalized body lacks, and which it has with nothing written
// under them but template placeholders or issue links.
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
      return !placeholders.includes(lineKey) && !ISSUE_LINK_ONLY.test(lineKey);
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
function buildComment({ hasIssue, missing, empty }, { repoUrl, branch }) {
  const guide = `${repoUrl}/blob/${branch}/contributing/pull-requests.md`;
  const lines = [
    MARKER,
    `Thanks for the PR! Before we review it, please fix the following so it follows our [contributing guidelines](${repoUrl}/blob/${branch}/CONTRIBUTING.md):`,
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
      `- **Fill in the PR template.** Keep its headings and answer each of them ([why](${guide}#filling-in-the-pr-template)):`,
      ...missing.map((heading) => `  - \`## ${heading}\` is missing`),
      ...empty.map((heading) => `  - \`## ${heading}\` is empty`),
    );
    if (empty.length > 0) {
      lines.push("  - Text inside `<!-- -->` is hidden on GitHub, so it doesn't count as an answer.");
    }
  }
  lines.push('', 'This comment updates when you edit the description.');
  return lines.join('\n');
}

// Replaces the comment once the PR follows the guidelines.
function buildPassComment({ repoUrl, branch }) {
  return [
    MARKER,
    `Thanks! The description now follows our [contributing guidelines](${repoUrl}/blob/${branch}/CONTRIBUTING.md).`,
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
