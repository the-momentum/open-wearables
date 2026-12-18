'use strict';

// Run: node --test .github/scripts/pr-guidelines/*.test.js

const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { after, before, describe, it } = require('node:test');

const { MARKER } = require('./check');
const run = require('./run');

const OWNER = 'the-momentum';
const REPO = 'open-wearables';
const FILLED = '## Why?\nBecause.\n## AI usage\nNone';

let workspace;

before(() => {
  workspace = fs.mkdtempSync(path.join(os.tmpdir(), 'pr-guidelines-'));
  fs.mkdirSync(path.join(workspace, '.github'));
  fs.writeFileSync(
    path.join(workspace, '.github/PULL_REQUEST_TEMPLATE.md'),
    '## Why?\n<!-- Tell us. -->\nCloses #\n## AI usage\n<!-- Tools. -->\n',
  );
});

after(() => fs.rmSync(workspace, { recursive: true, force: true }));

// Records what run() does through the API. `closing` lists the owners of the issues the PR
// closes, `issues` maps "owner/repo#N" to the API's issue data.
function fakeGithub({ closing = [], issues = {}, comments = [] } = {}) {
  const calls = { lookups: [], created: [], updated: [] };
  return {
    calls,
    graphql: async () => ({
      repository: {
        pullRequest: {
          closingIssuesReferences: { nodes: closing.map((login) => ({ repository: { owner: { login } } })) },
        },
      },
    }),
    paginate: async (method, params) => (await method(params)).data,
    rest: {
      issues: {
        get: async ({ owner, repo, issue_number }) => {
          const key = `${owner}/${repo}#${issue_number}`;
          calls.lookups.push(key);
          if (!issues[key]) {
            throw Object.assign(new Error('Not Found'), { status: 404 });
          }
          return { data: issues[key] };
        },
        listComments: async () => ({ data: comments }),
        createComment: async ({ body }) => calls.created.push(body),
        updateComment: async ({ comment_id, body }) => calls.updated.push({ comment_id, body }),
      },
    },
  };
}

async function check(body, github) {
  const core = { failed: null, setFailed: (message) => (core.failed = message) };
  const context = {
    repo: { owner: OWNER, repo: REPO },
    serverUrl: 'https://github.com',
    payload: { pull_request: { number: 50, body } },
  };
  await run({ github, context, core, workspace });
  return core;
}

const botComment = (body) => ({ id: 7, user: { login: 'github-actions[bot]' }, body });

describe('run', () => {
  it('comments and fails when the PR breaks the guidelines', async () => {
    const github = fakeGithub();

    const core = await check('## Summary\nStuff', github);

    assert.equal(github.calls.created.length, 1);
    assert.ok(github.calls.created[0].startsWith(MARKER));
    assert.match(github.calls.created[0], /Link the issue/);
    assert.match(github.calls.created[0], /`## AI usage` is missing/);
    assert.ok(core.failed);
  });

  it('updates its earlier comment instead of adding another', async () => {
    const github = fakeGithub({ comments: [botComment(`${MARKER}\nold`)] });

    await check('## Summary\nStuff', github);

    assert.equal(github.calls.created.length, 0);
    assert.equal(github.calls.updated.length, 1);
    assert.equal(github.calls.updated[0].comment_id, 7);
  });

  it("doesn't take over someone else's comment that contains the marker", async () => {
    const github = fakeGithub({
      comments: [
        { id: 8, user: { login: 'contributor' }, body: `${MARKER}\nhi` },
        { id: 9, user: { login: 'coderabbitai[bot]' }, body: `${MARKER}\nhi` },
      ],
    });

    await check('## Summary\nStuff', github);

    assert.equal(github.calls.created.length, 1);
    assert.equal(github.calls.updated.length, 0);
  });

  it('stays silent when the PR follows the guidelines from the start', async () => {
    const github = fakeGithub({ closing: [OWNER] });

    const core = await check(FILLED, github);

    assert.deepEqual(github.calls, { lookups: [], created: [], updated: [] });
    assert.equal(core.failed, null);
  });

  it("doesn't count an issue it closes in another owner's repository", async () => {
    const github = fakeGithub({ closing: ['encode'] });

    const core = await check(FILLED, github);

    assert.match(github.calls.created[0], /Link the issue/);
    assert.ok(core.failed);
  });

  it('turns its comment into a thank-you once the PR is fixed', async () => {
    const github = fakeGithub({ closing: [OWNER], comments: [botComment(`${MARKER}\nold`)] });

    const core = await check(FILLED, github);

    assert.equal(github.calls.updated.length, 1);
    assert.match(github.calls.updated[0].body, /^<!-- pr-guidelines-check -->\nThanks!/);
    assert.equal(core.failed, null);
  });

  it("doesn't edit a comment that would stay the same", async () => {
    const first = fakeGithub();
    await check('## Summary\nStuff', first);
    const github = fakeGithub({ comments: [botComment(first.calls.created[0])] });

    await check('## Summary\nStuff', github);

    assert.equal(github.calls.updated.length, 0);
  });

  it('accepts a #N that is an issue', async () => {
    const github = fakeGithub({ issues: { [`${OWNER}/${REPO}#12`]: { number: 12 } } });

    const core = await check(`${FILLED}\nCloses #12`, github);

    assert.equal(core.failed, null);
  });

  it('rejects #N that is a pull request or does not exist', async () => {
    const github = fakeGithub({ issues: { [`${OWNER}/${REPO}#11`]: { number: 11, pull_request: {} } } });

    const core = await check(`${FILLED}\nSee #11 and #13`, github);

    assert.deepEqual(github.calls.lookups, [`${OWNER}/${REPO}#11`, `${OWNER}/${REPO}#13`]);
    assert.match(github.calls.created[0], /Link the issue/);
    assert.ok(core.failed);
  });

  it('looks up at most 20 references', async () => {
    const github = fakeGithub();
    const refs = Array.from({ length: 25 }, (_, i) => `#${i + 100}`).join(' ');

    await check(`${FILLED}\n${refs}`, github);

    assert.equal(github.calls.lookups.length, 20);
  });
});
