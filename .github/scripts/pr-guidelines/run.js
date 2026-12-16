'use strict';

// Entry point for actions/github-script in .github/workflows/pr-guidelines.yml: checks the PR
// description against the PR template and for a linked issue, and keeps one bot comment up to date.

const fs = require('node:fs');
const path = require('node:path');

const {
  MARKER,
  buildComment,
  buildPassComment,
  checkTemplate,
  findIssueRefs,
  normalizeBody,
  parseTemplate,
} = require('./check');

const TEMPLATE_PATH = '.github/PULL_REQUEST_TEMPLATE.md';
// Plenty for a real description; stops a body full of #N from making a request for each.
const MAX_ISSUE_LOOKUPS = 20;
const CLOSING_ISSUES_QUERY = `
  query($owner: String!, $repo: String!, $number: Int!) {
    repository(owner: $owner, name: $repo) {
      pullRequest(number: $number) {
        closingIssuesReferences(first: 1) { totalCount }
      }
    }
  }`;

module.exports = async function run({ github, context, core, workspace = process.env.GITHUB_WORKSPACE }) {
  const { owner, repo } = context.repo;
  const pr = context.payload.pull_request;
  const body = normalizeBody(pr.body);
  // The base branch's template, so a template change needs no change here.
  const template = parseTemplate(fs.readFileSync(path.join(workspace, TEMPLATE_PATH), 'utf8'));

  const { missing, empty } = checkTemplate(body, template);
  const hasIssue = await hasLinkedIssue(github, { owner, repo, number: pr.number, body });
  const links = { repoUrl: `${context.serverUrl}/${owner}/${repo}`, branch: context.payload.repository.default_branch };
  const target = { owner, repo, number: pr.number };
  const existing = await findComment(github, target);

  if (!hasIssue || missing.length > 0 || empty.length > 0) {
    await upsertComment(github, target, existing, buildComment({ hasIssue, missing, empty }, links));
    core.setFailed('The PR does not follow the contributing guidelines yet, see the comment on the PR.');
  } else if (existing) {
    await upsertComment(github, target, existing, buildPassComment(links));
  }
};

// An issue linked in the sidebar or by a closing keyword, or any issue (not a pull request)
// the description points at.
async function hasLinkedIssue(github, { owner, repo, number, body }) {
  const { repository } = await github.graphql(CLOSING_ISSUES_QUERY, { owner, repo, number });
  if (repository.pullRequest.closingIssuesReferences.totalCount > 0) {
    return true;
  }
  const isSelf = (ref) =>
    ref.number === number && `${ref.owner}/${ref.repo}`.toLowerCase() === `${owner}/${repo}`.toLowerCase();
  const refs = findIssueRefs(body, { owner, repo }).filter((ref) => !isSelf(ref));
  for (const ref of refs.slice(0, MAX_ISSUE_LOOKUPS)) {
    if (await isIssue(github, ref)) {
      return true;
    }
  }
  return false;
}

async function isIssue(github, { owner, repo, number }) {
  try {
    const { data } = await github.rest.issues.get({ owner, repo, issue_number: number });
    return !data.pull_request;
  } catch (error) {
    // No such issue, deleted, or in a repository the token can't see.
    if (error.status === 404 || error.status === 410) {
      return false;
    }
    throw error;
  }
}

// The comment this check posted earlier. Someone else's comment that quotes the marker doesn't count.
async function findComment(github, { owner, repo, number }) {
  const comments = await github.paginate(github.rest.issues.listComments, {
    owner,
    repo,
    issue_number: number,
    per_page: 100,
  });
  return comments.find((comment) => comment.user?.login === 'github-actions[bot]' && comment.body?.startsWith(MARKER));
}

async function upsertComment(github, { owner, repo, number }, existing, body) {
  if (!existing) {
    await github.rest.issues.createComment({ owner, repo, issue_number: number, body });
  } else if (existing.body !== body) {
    await github.rest.issues.updateComment({ owner, repo, comment_id: existing.id, body });
  }
}
