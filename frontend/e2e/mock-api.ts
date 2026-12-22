/**
 * Stand-in for FastAPI so end-to-end tests walk the real sign-in path without
 * the full stack. Started by playwright.config.ts. Mirrors the contracts in
 * backend/app/api/routes/v1/{auth,token}.py.
 */
import {
	CREDENTIALS,
	DEFAULT_PASSWORD,
	DEVELOPER,
	PROVIDER_SETTINGS,
	createApiKey,
	createApplication,
	createInvitation,
	deleteApiKey,
	deleteApplication,
	deleteDeveloper,
	listApiKeys,
	listApplications,
	listDevelopers,
	listDeviceTypePriorities,
	listInvitations,
	listProviderPriorities,
	renameApiKey,
	resetSettings,
	resetLifecycle,
	resetSeed,
	resetSyncs,
	syncScans,
	listGlobalRuns,
	storedRun,
	lastSeed,
	queueSeed,
	SEED_PRESETS,
	SLEEP_PROFILES,
	lifecycleScans,
	readLifecycle,
	saveLifecycle,
	revokeInvitation,
	rotateApiKey,
	rotateApplicationSecret,
	saveDeviceTypePriorities,
	saveProviderPriorities,
	setLiveSyncMode,
	liveSyncCalls,
	setProviderEnabled,
	makeConnections,
	createSubscription,
	deleteSubscription,
	listSubscriptions,
	signingSecretFor,
	makeCoverage,
	makeDeliveries,
	makeEventTypes,
	makeDataSummary,
	makeDataTimeline,
	makeRecentRuns,
	makeSyncHistory,
	makeSystemInfo,
	deleteCycle,
	deleteSleep,
	makeActivity,
	activityTotals,
	makeBody,
	makeDataSources,
	deleteWorkout,
	makeCycles,
	makeMeals,
	deleteMeal,
	resetMeals,
	makeScores,
	makeSleep,
	sleepTotals,
	makeUsers,
	makeTimeseries,
	makeVitals,
	makeWorkouts,
	workoutTotals,
	workoutTypes,
	resetActivity,
	resetCycles,
	resetWebhooks,
	updateSubscription,
	resetScores,
	resetSleep,
	resetWorkouts,
	APP_HEALTH_TYPES
} from './fixtures';

// Mutable: the write endpoints change it, and /__reset restores it between tests.
let USERS = makeUsers();
/** Connections revoked during a test, so the detail endpoints agree with the list. */
let DISCONNECTED = new Set<string>();
/** Endpoints a test has asked to answer late, as they do for a user with years of data. */
let SLOW = new Set<string>();
const late = (name: string, ms: number) =>
	SLOW.has(name) ? new Promise((resolve) => setTimeout(resolve, ms)) : undefined;
/** Endpoints a test has asked to fail. */
let FAILING = new Set<string>();
let REGISTRATION_PENDING = false;
let LIFECYCLE_ENABLED = true;
let EMAIL_ENABLED = true;
let WEBHOOKS_ENABLED = true;
// Off by default, as MOBILE_APP_ENABLED is on the backend.
let MOBILE_APP_ENABLED = false;
let INSTANCE_SETTINGS = makeInstanceSettings();

function makeInstanceSettings() {
	return {
		organization_name: 'Acme Health',
		logo_url: null as string | null,
		support_email: 'help@acmehealth.com' as string | null,
		privacy_policy_url: null as string | null,
		terms_url: null as string | null,
		require_acceptance: false,
		legal_documents_version: 1,
		app_health_types: null as string[] | null,
		app_sync_days_back: null as number | null,
		updated_at: null as string | null
	};
}
/** Lets a test see what an instance with nothing rolled up yet looks like on the dashboard. */
let EMPTY_AGGREGATES = false;
/** What the default password earns at sign-in: a token with `required`/`recommended`, or a refusal. */
let PASSWORD_CHANGE: 'required' | 'recommended' | 'refused' = 'required';

const LOCKED_OUT_EMAIL = 'locked-out@example.com';

const DEFAULT_PASSWORD_REFUSED =
	"Signing in with the default password is disabled in production. Set the ADMIN_EMAIL and ADMIN_PASSWORD environment variables on the backend (backend/config/.env or your hosting provider's settings) to this account's email and a new password, then restart the backend.";

const PORT = Number(process.env.MOCK_API_PORT ?? 8787);

let issued = 0;
const validAccessTokens = new Set<string>();
const validRefreshTokens = new Set<string>();
// Backend GET routes without auth: a stale bearer token there is ignored, not refused.
const PUBLIC_PATHS = new Set([
	'/api/v1/oauth/providers',
	'/api/v1/meta/coverage',
	'/api/v1/webhooks/event-types'
]);

function issueTokens() {
	issued += 1;
	const access = `access-${issued}`;
	const refresh = `rt-${issued}`;
	validAccessTokens.add(access);
	validRefreshTokens.add(refresh);
	return { access_token: access, token_type: 'bearer', refresh_token: refresh, expires_in: 3600 };
}

const json = (body: unknown, status = 200) =>
	new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });

/** The `title` the API puts on each status it answers here. */
const TITLES: Record<number, string> = {
	400: 'Bad Request',
	401: 'Unauthorized',
	403: 'Forbidden',
	404: 'Not Found',
	409: 'Conflict',
	429: 'Too Many Requests',
	422: 'Unprocessable Content',
	500: 'Internal Server Error',
	503: 'Service Unavailable'
};

/** The API's RFC 9457 error body. */
const problem = (status: number, detail: string, code: string, extra: object = {}) =>
	new Response(JSON.stringify({ title: TITLES[status], status, detail, code, ...extra }), {
		status,
		headers: { 'Content-Type': 'application/problem+json' }
	});

/** A request FastAPI rejected before the endpoint ran. */
const invalid = (loc: (string | number)[], msg: string, type: string) =>
	problem(422, `${loc.join('.')}: ${msg}`, 'VALIDATION_ERROR', { errors: [{ loc, msg, type }] });

const server = Bun.serve({
	port: PORT,
	async fetch(request) {
		const { pathname } = new URL(request.url);

		if (pathname === '/__reset') {
			USERS = makeUsers();
			DISCONNECTED = new Set();
			SLOW = new Set();
			FAILING = new Set();
			REGISTRATION_PENDING = false;
			LIFECYCLE_ENABLED = true;
			EMAIL_ENABLED = true;
			WEBHOOKS_ENABLED = true;
			MOBILE_APP_ENABLED = false;
			INSTANCE_SETTINGS = makeInstanceSettings();
			EMPTY_AGGREGATES = false;
			PASSWORD_CHANGE = 'required';
			resetWorkouts();
			resetScores();
			resetSleep();
			resetActivity();
			resetCycles();
			resetMeals();
			resetWebhooks();
			resetSettings();
			resetLifecycle();
			resetSeed();
			resetSyncs();
			return new Response(null, { status: 204 });
		}

		// The portal pointed at another stack, or its SECRET_KEY rotated: tokens it
		// holds stop working. `access` keeps the refresh tokens, so renewing still works.
		const forgetMatch = pathname.match(/^\/__forget-tokens\/(access|all)$/);
		if (forgetMatch) {
			validAccessTokens.clear();
			if (forgetMatch[1] === 'all') validRefreshTokens.clear();
			return new Response(null, { status: 204 });
		}

		// As the backend does: a bearer token it did not issue is refused, except on public routes.
		const bearer = request.headers.get('authorization')?.replace('Bearer ', '');
		if (
			bearer !== undefined &&
			!(request.method === 'GET' && PUBLIC_PATHS.has(pathname)) &&
			!validAccessTokens.has(bearer)
		) {
			return json({ detail: 'Could not validate credentials' }, 401);
		}

		if (pathname === '/__empty-aggregates') {
			EMPTY_AGGREGATES = true;
			return new Response(null, { status: 204 });
		}

		if (pathname === '/__lifecycle-off') {
			LIFECYCLE_ENABLED = false;
			return new Response(null, { status: 204 });
		}

		if (pathname === '/__email-off') {
			EMAIL_ENABLED = false;
			return new Response(null, { status: 204 });
		}

		if (pathname === '/__not-production') {
			PASSWORD_CHANGE = 'recommended';
			return new Response(null, { status: 204 });
		}

		if (pathname === '/__refuse-default-password') {
			PASSWORD_CHANGE = 'refused';
			return new Response(null, { status: 204 });
		}

		if (pathname === '/__webhooks-off') {
			WEBHOOKS_ENABLED = false;
			return new Response(null, { status: 204 });
		}

		if (pathname === '/__mobile-app-on') {
			MOBILE_APP_ENABLED = true;
			return new Response(null, { status: 204 });
		}

		if (pathname === '/__registration-pending') {
			REGISTRATION_PENDING = true;
			return new Response(null, { status: 204 });
		}

		const failMatch = pathname.match(/^\/__fail\/([a-z-]+)$/);
		if (failMatch) {
			FAILING.add(failMatch[1]);
			return new Response(null, { status: 204 });
		}

		if (pathname === '/api/v1/config') {
			return json({
				outgoing_webhooks_enabled: WEBHOOKS_ENABLED,
				data_lifecycle_enabled: LIFECYCLE_ENABLED,
				email_enabled: EMAIL_ENABLED,
				mobile_app_enabled: MOBILE_APP_ENABLED
			});
		}

		if (pathname === '/api/v1/app-registration' && request.method === 'GET') {
			if (FAILING.has('app-registration')) {
				return problem(500, 'Internal Server Error', 'INTERNAL_SERVER_ERROR');
			}
			if (REGISTRATION_PENDING) {
				return json({
					registered: true,
					instance_id: '00000000-0000-4000-8000-000000000001',
					status: 'pending_verification',
					admin_email: CREDENTIALS.email,
					marketing_consent: false,
					terms_version: '2026-10',
					email_verified_at: null,
					registered_at: '2026-09-08T12:00:00Z'
				});
			}
			return json({
				registered: false,
				instance_id: null,
				status: null,
				admin_email: null,
				marketing_consent: null,
				terms_version: null,
				email_verified_at: null,
				registered_at: null
			});
		}

		if (pathname === '/api/v1/instance/settings') {
			if (request.method === 'PATCH') {
				const { bump_legal_documents_version: bump, ...update } = await request.json();
				INSTANCE_SETTINGS = {
					...INSTANCE_SETTINGS,
					...update,
					legal_documents_version: INSTANCE_SETTINGS.legal_documents_version + (bump ? 1 : 0)
				};
			}
			return json(INSTANCE_SETTINGS);
		}

		if (pathname === '/api/v1/instance/app-health-types') {
			return FAILING.has('app-health-types')
				? problem(500, 'Internal Server Error', 'INTERNAL_SERVER_ERROR')
				: json(APP_HEALTH_TYPES);
		}

		const slowMatch = pathname.match(/^\/__slow\/([a-z-]+)$/);
		if (slowMatch) {
			SLOW.add(slowMatch[1]);
			return new Response(null, { status: 204 });
		}

		if (pathname === '/api/v1/auth/login') {
			const form = await request.formData();
			const password = form.get('password');
			if (form.get('username') === LOCKED_OUT_EMAIL) {
				return problem(
					429,
					'Too many failed login attempts. Try again later.',
					'TOO_MANY_REQUESTS'
				);
			}
			// Like the API: refused before the account lookup, so any email gets the same answer.
			if (password === DEFAULT_PASSWORD && PASSWORD_CHANGE === 'refused') {
				return problem(403, DEFAULT_PASSWORD_REFUSED, 'FORBIDDEN');
			}
			if (form.get('username') !== CREDENTIALS.email) {
				return problem(401, 'Incorrect email or password', 'UNAUTHORIZED');
			}
			if (password === DEFAULT_PASSWORD) {
				return json({ ...issueTokens(), password_change: PASSWORD_CHANGE });
			}
			return password === CREDENTIALS.password
				? json(issueTokens())
				: problem(401, 'Incorrect email or password', 'UNAUTHORIZED');
		}

		if (pathname === '/api/v1/auth/me') {
			const token = request.headers.get('authorization')?.replace('Bearer ', '') ?? '';
			return validAccessTokens.has(token)
				? json(DEVELOPER)
				: problem(401, 'Unauthorized', 'UNAUTHORIZED');
		}

		const connectTokenMatch = pathname.match(/^\/api\/v1\/users\/([^/]+)\/connect-token$/);
		if (connectTokenMatch && request.method === 'POST') {
			const token = request.headers.get('authorization')?.replace('Bearer ', '') ?? '';
			if (!validAccessTokens.has(token)) return problem(401, 'Unauthorized', 'UNAUTHORIZED');
			return json({
				token: `connect-${connectTokenMatch[1]}`,
				expires_at: '2099-01-01T00:00:00Z',
				pair_url: ''
			});
		}

		if (pathname === '/__provider') {
			return Response.redirect(new URL(request.url).searchParams.get('to') ?? '/', 302);
		}

		const authorizeMatch = pathname.match(/^\/api\/v1\/oauth\/([^/]+)\/authorize$/);
		if (authorizeMatch) {
			const provider = authorizeMatch[1];
			// Like the API: the connect token is bound to the one user it was minted for.
			const userId = new URL(request.url).searchParams.get('user_id');
			const connectToken = request.headers.get('x-open-wearables-connect-token') ?? '';
			if (!connectToken.startsWith('connect-')) {
				return problem(401, 'Invalid or expired connect token', 'UNAUTHORIZED');
			}
			if (connectToken !== `connect-${userId}`) {
				return problem(403, 'Token does not match user_id', 'FORBIDDEN');
			}
			// Enabled but missing its client credentials: on the pairing page, and still failing.
			if (provider === 'suunto') {
				return problem(400, 'Provider credentials are not configured.', 'BAD_REQUEST');
			}
			// A real provider sends the browser to redirect_uri once the person consents, and the
			// callback adds the result. `/__provider` stands in for its sign-in page: on another
			// origin than the portal, because that is what the portal has to be allowed to redirect to.
			const redirectUri = new URL(
				new URL(request.url).searchParams.get('redirect_uri') ?? '/',
				'http://placeholder'
			);
			redirectUri.searchParams.set('provider', provider);
			redirectUri.searchParams.set('status', 'success');
			const target =
				redirectUri.origin === 'http://placeholder'
					? `${redirectUri.pathname}${redirectUri.search}`
					: `http://localhost:${PORT}/__provider?${new URLSearchParams({ to: redirectUri.toString() })}`;
			return json({ authorization_url: target, state: 'state-1' });
		}

		if (pathname === '/api/v1/webhooks/event-types') {
			return json(makeEventTypes());
		}

		// As the backend does: the event types are a static list, the rest needs Svix.
		if (!WEBHOOKS_ENABLED && pathname.startsWith('/api/v1/webhooks/endpoints')) {
			return problem(
				503,
				'Outgoing webhooks are not enabled (set OUTGOING_WEBHOOKS_ENABLED=true in the backend environment).',
				'SERVICE_UNAVAILABLE'
			);
		}

		const testMatch = pathname.match(/^\/api\/v1\/webhooks\/endpoints\/([^/]+)\/test$/);
		if (testMatch && request.method === 'POST') {
			const { event_type } = await request.json();
			// The real thing queues it, so a delivery does not appear at once.
			return json({ message: 'Test event sent successfully.', message_id: `msg_${event_type}` });
		}

		const secretMatch = pathname.match(/^\/api\/v1\/webhooks\/endpoints\/([^/]+)\/secret$/);
		if (secretMatch && request.method === 'GET') {
			const secret = signingSecretFor(secretMatch[1]);
			return secret ? json(secret) : problem(404, 'Not found', 'NOT_FOUND');
		}

		const attemptsMatch = pathname.match(/^\/api\/v1\/webhooks\/endpoints\/([^/]+)\/attempts$/);
		if (attemptsMatch) {
			return json(makeDeliveries(new URL(request.url).searchParams));
		}

		const endpointMatch = pathname.match(/^\/api\/v1\/webhooks\/endpoints\/([^/]+)$/);
		if (endpointMatch) {
			if (request.method === 'DELETE') {
				return deleteSubscription(endpointMatch[1])
					? new Response(null, { status: 204 })
					: problem(404, 'Not found', 'NOT_FOUND');
			}
			if (request.method === 'PATCH') {
				const updated = updateSubscription(endpointMatch[1], await request.json());
				return updated ? json(updated) : problem(404, 'Not found', 'NOT_FOUND');
			}
		}

		if (pathname === '/api/v1/webhooks/endpoints') {
			if (request.method === 'POST') {
				const body = await request.json();
				if (!String(body.url ?? '').startsWith('https://')) {
					return invalid(['body', 'url'], 'Webhook URL must use HTTPS', 'value_error');
				}
				return json(createSubscription(body), 201);
			}
			return json(listSubscriptions());
		}

		if (pathname === '/api/v1/meta/coverage') {
			return json(makeCoverage());
		}

		if (pathname === '/api/v1/dashboard/stats') {
			const info = makeSystemInfo();
			if (EMPTY_AGGREGATES) info.data_points.aggregated = 0;
			return json(info);
		}

		if (pathname === '/api/v1/oauth/providers') {
			if (request.method === 'PUT') {
				const { providers } = await request.json();
				return json(setProviderEnabled(providers));
			}
			return json(PROVIDER_SETTINGS);
		}

		const liveSyncMatch = pathname.match(/^\/api\/v1\/oauth\/providers\/([^/]+)$/);
		if (liveSyncMatch && request.method === 'PUT') {
			const { live_sync_mode } = await request.json();
			const updated = setLiveSyncMode(liveSyncMatch[1], live_sync_mode);
			return updated ? json(updated) : problem(404, 'Not found', 'NOT_FOUND');
		}

		// ------------------------------------------------------------ settings --

		if (pathname === '/__sync-scans') {
			return json({ scans: syncScans() });
		}

		if (pathname === '/api/v1/sync/runs') {
			return json(listGlobalRuns(new URL(request.url).searchParams));
		}

		const storedMatch = pathname.match(/^\/api\/v1\/sync\/history\/([^/]+)$/);
		if (storedMatch) {
			const stored = storedRun(decodeURIComponent(storedMatch[1]));
			return stored ? json(stored) : problem(404, 'Sync run not found', 'NOT_FOUND');
		}

		if (pathname === '/__live-sync-calls') {
			return json({ calls: liveSyncCalls() });
		}

		if (pathname === '/__last-seed') {
			return json({ request: lastSeed() });
		}

		if (pathname === '/api/v1/settings/seed/presets') return json(SEED_PRESETS);
		if (pathname === '/api/v1/settings/seed/sleep-profiles') return json(SLEEP_PROFILES);

		if (pathname === '/api/v1/settings/seed' && request.method === 'POST') {
			const body = await request.json();
			if (body.num_users < 1) {
				return invalid(
					['body', 'num_users'],
					'Input should be greater than or equal to 1',
					'greater_than_equal'
				);
			}
			if (body.num_users > 10) {
				return invalid(
					['body', 'num_users'],
					'Input should be less than or equal to 10',
					'less_than_equal'
				);
			}
			return json(queueSeed(body), 202);
		}

		if (pathname === '/__lifecycle-scans') {
			return json({ scans: lifecycleScans() });
		}

		if (pathname === '/api/v1/settings/archival/run' && request.method === 'POST') {
			return json({ task_id: 'task-1', status: 'dispatched' }, 202);
		}

		if (pathname === '/api/v1/settings/archival') {
			if (request.method === 'PUT') {
				const body = await request.json();
				const out = (days: unknown, max: number) =>
					days !== null &&
					(!Number.isInteger(days) || (days as number) < 1 || (days as number) > max);
				const limits = [['delete_after_days', 7300]] as const;
				const [field, max] = limits.find(([name, max]) => out(body[name], max)) ?? [];
				if (field) {
					const days = body[field];
					if (!Number.isInteger(days)) {
						return invalid(
							['body', field],
							'Input should be a valid integer, got a number with a fractional part',
							'int_from_float'
						);
					}
					if (days < 1) {
						return invalid(
							['body', field],
							'Input should be greater than or equal to 1',
							'greater_than_equal'
						);
					}
					return invalid(
						['body', field],
						`Input should be less than or equal to ${max}`,
						'less_than_equal'
					);
				}
				return json(saveLifecycle(body));
			}
			return json(readLifecycle());
		}

		const keyMatch = pathname.match(/^\/api\/v1\/developer\/api-keys\/([^/]+)(\/rotate)?$/);
		if (keyMatch) {
			const [, id, rotating] = keyMatch;
			if (rotating && request.method === 'POST') {
				const rotated = rotateApiKey(id);
				return rotated ? json(rotated) : problem(404, 'Not found', 'NOT_FOUND');
			}
			if (request.method === 'PATCH') {
				const { name } = await request.json();
				const renamed = renameApiKey(id, name);
				return renamed ? json(renamed) : problem(404, 'Not found', 'NOT_FOUND');
			}
			if (request.method === 'DELETE') {
				return deleteApiKey(id)
					? new Response(null, { status: 204 })
					: problem(404, 'Not found', 'NOT_FOUND');
			}
		}

		if (pathname === '/api/v1/developer/api-keys') {
			if (request.method === 'POST') {
				const { name } = await request.json();
				if (!String(name ?? '').trim())
					return invalid(['body', 'name'], 'Name is required', 'value_error');
				return json(createApiKey(name), 201);
			}
			return json(listApiKeys());
		}

		const appMatch = pathname.match(/^\/api\/v1\/applications\/([^/]+)(\/rotate-secret)?$/);
		if (appMatch) {
			const [, appId, rotating] = appMatch;
			if (rotating && request.method === 'POST') {
				const rotated = rotateApplicationSecret(appId);
				return rotated ? json(rotated) : problem(404, 'Not found', 'NOT_FOUND');
			}
			if (request.method === 'DELETE') {
				return deleteApplication(appId)
					? new Response(null, { status: 204 })
					: problem(404, 'Not found', 'NOT_FOUND');
			}
		}

		if (pathname === '/api/v1/applications') {
			if (request.method === 'POST') {
				const { name } = await request.json();
				return json(createApplication(name), 201);
			}
			return json(listApplications());
		}

		if (pathname === '/api/v1/priorities/providers') {
			if (request.method === 'PUT') {
				const { priorities } = await request.json();
				return json(saveProviderPriorities(priorities));
			}
			return json(listProviderPriorities());
		}

		if (pathname === '/api/v1/priorities/device-types') {
			if (request.method === 'PUT') {
				const { priorities } = await request.json();
				return json(saveDeviceTypePriorities(priorities));
			}
			return json(listDeviceTypePriorities());
		}

		if (pathname === '/api/v1/developers') {
			return json(listDevelopers());
		}

		const developerMatch = pathname.match(/^\/api\/v1\/developers\/([^/]+)$/);
		if (developerMatch && request.method === 'DELETE') {
			return deleteDeveloper(developerMatch[1])
				? new Response(null, { status: 204 })
				: problem(404, 'Not found', 'NOT_FOUND');
		}

		const invitationMatch = pathname.match(/^\/api\/v1\/invitations\/([^/]+)(\/resend)?$/);
		if (invitationMatch) {
			const [, id, resending] = invitationMatch;
			if (resending && request.method === 'POST') return json({ message: 'Invitation resent.' });
			if (request.method === 'DELETE') {
				return revokeInvitation(id)
					? new Response(null, { status: 204 })
					: problem(404, 'Not found', 'NOT_FOUND');
			}
		}

		if (pathname === '/api/v1/invitations/accept' && request.method === 'POST') {
			const { token } = await request.json();
			// The real endpoint's own answers: the page reads their codes.
			if (token === 'invite-expired')
				return problem(400, 'Invitation has expired', 'INVITATION_EXPIRED');
			if (token === 'invite-used')
				return problem(400, 'Invitation is accepted', 'INVITATION_ALREADY_ACCEPTED');
			if (token === 'invite-revoked')
				return problem(400, 'Invitation is revoked', 'INVITATION_WITHDRAWN');
			if (token === 'invite-strict') {
				return invalid(
					['body', 'password'],
					'String should have at least 12 characters',
					'string_too_short'
				);
			}
			if (token === 'invite-down') return problem(500, 'Internal server error', 'INTERNAL_ERROR');
			if (token === 'invite-new') {
				return json({ ...DEVELOPER, id: 'dev-new', email: 'ada@example.com' }, 201);
			}
			if (token !== 'invite-ok') return problem(404, 'Invitation not found', 'NOT_FOUND');
			// The mock only signs in its one developer, so this "new" account is them.
			return json(DEVELOPER, 201);
		}

		if (pathname === '/api/v1/invitations') {
			if (request.method === 'POST') {
				const { email } = await request.json();
				if (listDevelopers().some((developer) => developer.email === email)) {
					return problem(409, 'That person is already on the team.', 'CONFLICT');
				}
				return json(createInvitation(email), 201);
			}
			return json(listInvitations());
		}

		if (pathname === '/api/v1/auth/change-password' && request.method === 'POST') {
			const { current_password } = await request.json();
			return [CREDENTIALS.password, DEFAULT_PASSWORD].includes(current_password)
				? json({ message: 'Password updated successfully.' })
				: problem(400, 'Incorrect current password', 'BAD_REQUEST');
		}

		if (pathname === '/api/v1/users' && request.method === 'POST') {
			const body = await request.json();
			if (USERS.some((user) => body.email && user.email === body.email)) {
				return problem(409, 'User with this email already exists.', 'CONFLICT');
			}
			const created = {
				id: `00000000-0000-4000-8000-${String(USERS.length + 1).padStart(12, '0')}`,
				created_at: new Date().toISOString(),
				first_name: body.first_name ?? null,
				last_name: body.last_name ?? null,
				email: body.email ?? null,
				external_user_id: body.external_user_id ?? null,
				last_synced_at: null,
				last_synced_provider: null,
				has_active_connection: false,
				connections: []
			};
			USERS.unshift(created);
			return json(created, 201);
		}

		const inviteMatch = pathname.match(/^\/api\/v1\/users\/([^/]+)\/invitation-code$/);
		if (inviteMatch && request.method === 'POST') {
			return json(
				{
					id: 'invite-1',
					code: 'ABCD2345',
					user_id: inviteMatch[1],
					expires_at: '2026-09-09T12:00:00Z',
					created_at: '2026-09-08T12:00:00Z',
					invite_url: 'https://connect.openwearables.io/i#v=1&h=localhost:8787&c=ABCD-2345',
					qr_svg: '<svg xmlns="http://www.w3.org/2000/svg" width="8" height="8"></svg>'
				},
				201
			);
		}

		const connectionMatch = pathname.match(
			/^\/api\/v1\/users\/([^/]+)\/connections\/([^/]+)(\/data)?$/
		);
		if (connectionMatch && request.method === 'DELETE') {
			const user = USERS.find((candidate) => candidate.id === connectionMatch[1]);
			if (!user) return problem(404, 'User not found', 'NOT_FOUND');
			// Both revoke and purge end the connection, which is what the UI reads.
			user.connections = user.connections.filter((c) => c.provider !== connectionMatch[2]);
			DISCONNECTED.add(`${connectionMatch[1]}:${connectionMatch[2]}`);
			return new Response(null, { status: 204 });
		}

		const syncMatch = pathname.match(
			/^\/api\/v1\/providers\/([^/]+)\/users\/([^/]+)\/sync(\/historical)?$/
		);
		if (syncMatch && request.method === 'POST') {
			return json({ status: 'queued', provider: syncMatch[1] });
		}

		const eventMatch = pathname.match(
			/^\/api\/v1\/users\/([^/]+)\/events\/(workouts|sleep|menstrual-cycles|meals)\/([^/]+)$/
		);
		if (eventMatch && request.method === 'DELETE') {
			const remove = {
				workouts: deleteWorkout,
				sleep: deleteSleep,
				'menstrual-cycles': deleteCycle,
				meals: deleteMeal
			}[eventMatch[2]]!;
			return remove(eventMatch[3])
				? new Response(null, { status: 204 })
				: problem(404, 'Not found', 'NOT_FOUND');
		}

		const detailMatch = pathname.match(/^\/api\/v1\/users\/([^/]+)(\/.+)?$/);
		if (detailMatch && request.method === 'GET') {
			const user = USERS.find((candidate) => candidate.id === detailMatch[1]);
			if (!user) return problem(404, 'User not found', 'NOT_FOUND');

			const connected = user.connections.length > 0;
			switch (detailMatch[2]) {
				case undefined: {
					// The backend derives these from the connections, so the mock must
					// too - otherwise the header contradicts the provider cards.
					const latest = connected ? makeConnections(user.id)[0] : null;
					return json({
						...user,
						last_synced_at: latest?.last_synced_at ?? null,
						last_synced_provider: latest?.provider ?? null,
						has_active_connection: connected,
						connections: null
					});
				}
				case '/connections':
					return json(
						connected
							? makeConnections(user.id).filter(
									(c) => !DISCONNECTED.has(`${user.id}:${c.provider}`)
								)
							: []
					);
				case '/sync/history':
					return json(connected ? makeSyncHistory(user.id) : []);
				case '/summaries/data':
					return json(makeDataSummary());
				case '/summaries/data/timeline': {
					const query = new URL(request.url).searchParams;
					return json(
						makeDataTimeline(
							query.get('bucket') ?? 'day',
							query.get('group_by') ?? 'provider',
							query.get('provider') ?? ''
						)
					);
				}
				case '/summaries/body':
					return json(connected ? makeBody() : null);
				case '/data-sources':
					return json(connected ? makeDataSources() : { items: [], total: 0 });
				case '/timeseries': {
					const query = new URL(request.url).searchParams;
					// The body tab asks for vitals; every other caller asks for a
					// session's own sensors.
					return json(
						query.getAll('types').includes('resting_heart_rate')
							? makeVitals(query)
							: makeTimeseries(query)
					);
				}
				case '/events/workouts/types':
					return json(workoutTypes());
				case '/events/workouts':
					return json(makeWorkouts(new URL(request.url).searchParams));
				case '/events/workouts/totals':
					await late('workouts-summary', 600);
					return json(workoutTotals(new URL(request.url).searchParams));
				case '/summaries/activity':
					await late('activity', 1500);
					return json(makeActivity(new URL(request.url).searchParams));
				case '/summaries/activity/totals':
					return json(activityTotals(new URL(request.url).searchParams));
				case '/health-scores':
					// Gated like the other data endpoints: a user with no connection has
					// nothing scored, which is the empty state worth testing.
					return json(
						connected
							? makeScores(new URL(request.url).searchParams)
							: { data: [], pagination: { total_count: 0, has_more: false } }
					);
				case '/events/menstrual-cycles':
					// Gated like the other data endpoints, and only for the user the
					// detail route marks as having this data.
					return json(
						user.first_name === 'Zofia'
							? makeCycles(new URL(request.url).searchParams)
							: { data: [], pagination: { has_more: false, total_count: 0 } }
					);
				case '/events/meals':
					return json(makeMeals(new URL(request.url).searchParams));
				case '/events/sleep':
					return json(makeSleep(new URL(request.url).searchParams));
				case '/events/sleep/totals':
					return json(sleepTotals(new URL(request.url).searchParams));
				case '/sync/runs':
					return json(connected ? makeRecentRuns(user.id) : []);
				default:
					return problem(404, 'Not found', 'NOT_FOUND');
			}
		}

		const userMatch = pathname.match(/^\/api\/v1\/users\/([^/]+)$/);
		if (userMatch && request.method !== 'GET') {
			const index = USERS.findIndex((user) => user.id === userMatch[1]);
			if (index === -1) return problem(404, 'Not found', 'NOT_FOUND');

			if (request.method === 'DELETE') return json(USERS.splice(index, 1)[0]);

			const body = await request.json();
			if (body.email && USERS.some((user, i) => i !== index && user.email === body.email)) {
				return problem(409, 'User with this email already exists.', 'CONFLICT');
			}
			Object.assign(USERS[index], {
				first_name: body.first_name ?? null,
				last_name: body.last_name ?? null,
				email: body.email ?? null,
				external_user_id: body.external_user_id ?? null
			});
			return json(USERS[index]);
		}

		if (pathname === '/api/v1/users') {
			const params = new URL(request.url).searchParams;
			const search = params.get('search')?.toLowerCase() ?? '';
			const page = Number(params.get('page') ?? 1);
			const limit = Number(params.get('limit') ?? 20);
			const includeConnections = params.getAll('include').includes('connections');

			const wantedProviders = params.getAll('provider');

			let matched = USERS.filter((user) => {
				if (
					search &&
					![user.first_name, user.last_name, user.email, user.id]
						.join(' ')
						.toLowerCase()
						.includes(search)
				) {
					return false;
				}
				if (
					wantedProviders.length > 0 &&
					!user.connections.some((c) => wantedProviders.includes(c.provider))
				) {
					return false;
				}
				return true;
			});

			const direction = params.get('sort_order') === 'asc' ? 1 : -1;
			const key = params.get('sort_by') ?? 'created_at';
			matched = [...matched].sort((a, b) => {
				const left = key === 'name' ? `${a.first_name} ${a.last_name}` : String(a[key] ?? '');
				const right = key === 'name' ? `${b.first_name} ${b.last_name}` : String(b[key] ?? '');
				return left.localeCompare(right) * direction;
			});

			const items = matched.slice((page - 1) * limit, page * limit).map((user) => ({
				...user,
				connections: includeConnections ? user.connections : null
			}));

			return json({
				items,
				total: matched.length,
				page,
				limit,
				pages: Math.ceil(matched.length / limit),
				has_next: page * limit < matched.length,
				has_prev: page > 1
			});
		}

		if (pathname === '/api/v1/token/refresh') {
			const { refresh_token } = await request.json();
			if (!validRefreshTokens.has(refresh_token)) return problem(401, 'Invalid', 'UNAUTHORIZED');
			// The real backend rotates: the old token stops working.
			validRefreshTokens.delete(refresh_token);
			return json(issueTokens());
		}

		if (pathname === '/api/v1/token/revoke') {
			const { refresh_token } = await request.json();
			validRefreshTokens.delete(refresh_token);
			return new Response(null, { status: 204 });
		}

		return problem(404, 'Not found', 'NOT_FOUND');
	}
});

console.log(`mock api listening on ${server.url}`);
