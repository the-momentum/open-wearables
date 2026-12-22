export const CREDENTIALS = { email: 'dev@example.com', password: 'correct-horse' };

/** The backend's public seed password; signing in with it asks for a new one. */
export const DEFAULT_PASSWORD = 'your-secure-password';

export const DEVELOPER = {
	id: '00000000-0000-4000-8000-000000000001',
	email: CREDENTIALS.email,
	first_name: 'Test',
	last_name: 'Developer',
	created_at: '2026-01-01T00:00:00Z'
};

/** A few of the types the backend lists for the Connect app, in its catalog order. */
export const APP_HEALTH_TYPES = [
	{ name: 'Activity', types: ['steps', 'flightsClimbed'] },
	{ name: 'Heart and lungs', types: ['heartRate', 'heartRateVariabilitySDNN'] },
	{ name: 'Nutrition', types: ['dietaryWater', 'dietaryVitaminC'] }
];

export const PROVIDERS = ['garmin', 'oura', 'whoop', 'suunto'];

/** Garmin is webhook-only and Whoop is off, so the settings rows are not all alike. */
const buildProviderSettings = () =>
	PROVIDERS.map((provider) => ({
		provider,
		name: provider[0].toUpperCase() + provider.slice(1),
		has_cloud_api: true,
		is_enabled: provider !== 'whoop',
		icon_url: `/static/provider-icons/${provider}.svg`,
		live_sync_mode: provider === 'garmin' ? 'webhook' : 'pull',
		live_sync_configurable: provider === 'oura' || provider === 'suunto'
	}));

export let PROVIDER_SETTINGS = buildProviderSettings();

export const setProviderEnabled = (providers: Record<string, boolean>) => {
	for (const setting of PROVIDER_SETTINGS) {
		if (setting.provider in providers) setting.is_enabled = providers[setting.provider];
	}
	return PROVIDER_SETTINGS;
};

/** Each call reconciles webhook subscriptions on the real backend, so tests count them. */
let LIVE_SYNC_CALLS = 0;
export const liveSyncCalls = () => LIVE_SYNC_CALLS;

export const setLiveSyncMode = (provider: string, mode: string) => {
	LIVE_SYNC_CALLS += 1;
	const found = PROVIDER_SETTINGS.find((setting) => setting.provider === provider);
	if (found) found.live_sync_mode = mode;
	return found ?? null;
};

/** 47 users: enough for three pages at 20, with a memorable one to search for. */
/** Mirrors UserRead; declared here so e2e files need no #lib alias. */
export type MockUser = {
	id: string;
	created_at: string;
	first_name: string | null;
	last_name: string | null;
	email: string | null;
	external_user_id: string | null;
	last_synced_at: string | null;
	last_synced_provider: string | null;
	has_active_connection: boolean;
	connections: { provider: string; status: 'active'; last_synced_at: string }[];
};

/** A fresh set per test: the mock mutates its copy. */
export const makeUsers = (): MockUser[] =>
	Array.from({ length: 47 }, (_, index) => {
		const n = index + 1;
		return {
			id: `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`,
			created_at: new Date(Date.UTC(2026, 0, 1 + n)).toISOString(),
			first_name: n === 7 ? 'Zofia' : `User${n}`,
			last_name: n === 7 ? 'Kowalska' : 'Test',
			email: n === 7 ? 'zofia@example.com' : `user${n}@example.com`,
			external_user_id: `ext-${String(n).padStart(4, '0')}`,
			last_synced_at: n % 3 === 0 ? null : new Date(Date.UTC(2026, 8, 1 + (n % 4))).toISOString(),
			last_synced_provider: n % 3 === 0 ? null : PROVIDERS[n % PROVIDERS.length],
			has_active_connection: n % 3 !== 0,
			connections:
				n % 3 === 0
					? []
					: [
							{
								provider: PROVIDERS[n % PROVIDERS.length],
								status: 'active' as const,
								last_synced_at: new Date(Date.UTC(2026, 8, 1 + (n % 4))).toISOString()
							}
						]
		};
	});

export type MockConnection = {
	id: string;
	user_id: string;
	provider: string;
	provider_user_id: string | null;
	provider_username: string | null;
	scope: string | null;
	status: 'active' | 'revoked' | 'expired';
	last_synced_at: string | null;
	created_at: string;
	updated_at: string;
	icon_url: string | null;
	max_historical_days: number | null;
	rest_pull: boolean;
	webhook_stream: boolean;
	webhook_ping: boolean;
	webhook_callback: boolean;
	live_sync_mode: string | null;
	linked_user_ids: string[];
};

/**
 * Mirrors UserConnectionWithCapabilities, with each provider's real
 * capabilities - the backend rejects webhook_stream together with webhook_ping,
 * so a fixture must not set both. Three cards: one webhook-only provider (no
 * Sync now), one pull provider (both buttons), one expired (no buttons).
 */
export const makeConnections = (userId: string): MockConnection[] => [
	{
		id: `${userId}-garmin`,
		user_id: userId,
		provider: 'garmin',
		provider_user_id: 'garmin-42',
		provider_username: 'zofia.k',
		scope: 'activity sleep',
		status: 'active',
		last_synced_at: '2026-09-04T06:30:00Z',
		created_at: '2026-02-01T10:00:00Z',
		updated_at: '2026-09-04T06:30:00Z',
		icon_url: '/static/provider-icons/garmin.svg',
		max_historical_days: 30,
		rest_pull: false,
		webhook_stream: true,
		webhook_ping: false,
		webhook_callback: true,
		live_sync_mode: 'webhook',
		linked_user_ids: []
	},
	{
		id: `${userId}-oura`,
		user_id: userId,
		provider: 'oura',
		provider_user_id: 'oura-7',
		provider_username: null,
		scope: 'personal daily heartrate workout',
		status: 'active',
		last_synced_at: '2026-09-03T22:05:00Z',
		created_at: '2026-03-11T09:00:00Z',
		updated_at: '2026-09-03T22:05:00Z',
		icon_url: '/static/provider-icons/oura.svg',
		max_historical_days: null,
		rest_pull: true,
		webhook_stream: false,
		webhook_ping: true,
		webhook_callback: false,
		live_sync_mode: 'pull',
		linked_user_ids: ['00000000-0000-4000-8000-000000000009']
	},
	{
		id: `${userId}-suunto`,
		user_id: userId,
		provider: 'suunto',
		provider_user_id: 'suunto-3',
		provider_username: null,
		// Garmin and Suunto configure an empty scope, so there is no badge at all.
		scope: null,
		status: 'expired',
		last_synced_at: '2026-07-19T22:05:00Z',
		created_at: '2026-04-02T09:00:00Z',
		updated_at: '2026-07-19T22:05:00Z',
		icon_url: '/static/provider-icons/suunto.svg',
		max_historical_days: null,
		rest_pull: true,
		webhook_stream: true,
		webhook_ping: false,
		webhook_callback: false,
		live_sync_mode: 'webhook',
		linked_user_ids: []
	}
];

/** Postgres-backed: historical runs only, and not limited to 24h. */
export const makeSyncHistory = (userId: string) => [
	{
		run_key: 'run_hist_1',
		user_id: userId,
		provider: 'garmin',
		source: 'backfill',
		scope: 'historical' as const,
		status: 'success' as const,
		trace_id: null,
		window_start: '2026-08-05T00:00:00Z',
		window_end: '2026-09-04T00:00:00Z',
		started_at: '2026-09-04T06:00:00Z',
		ended_at: '2026-09-04T06:04:30Z',
		items_inserted: 8421,
		items_updated: 12,
		error: null
	},
	{
		run_key: 'run_hist_2',
		user_id: userId,
		provider: 'oura',
		source: 'pull',
		scope: 'historical' as const,
		status: 'failed' as const,
		trace_id: null,
		window_start: '2025-07-19T00:00:00Z',
		window_end: '2026-07-19T00:00:00Z',
		started_at: '2026-07-19T22:00:00Z',
		ended_at: '2026-07-19T22:05:00Z',
		items_inserted: 0,
		items_updated: 0,
		error: 'Token expired while fetching daily_sleep'
	}
];

/** Redis-backed: last 24h, every scope. */
export const makeRecentRuns = (userId: string) => [
	{
		run_id: 'run_live_1',
		user_id: userId,
		provider: 'garmin',
		source: 'webhook',
		stage: 'processing',
		status: 'in_progress',
		message: 'Writing heart rate samples',
		progress: 0.6,
		items_processed: 120,
		items_total: 200,
		error: null,
		started_at: '2026-09-05T08:00:00Z',
		ended_at: null,
		last_update: '2026-09-05T08:01:00Z'
	},
	{
		run_id: 'run_live_2',
		user_id: userId,
		provider: 'oura',
		source: 'pull',
		stage: 'completed',
		status: 'success',
		message: null,
		progress: 1,
		items_processed: 48,
		items_total: 48,
		error: null,
		started_at: '2026-09-05T05:00:00Z',
		ended_at: '2026-09-05T05:00:20Z',
		last_update: '2026-09-05T05:00:20Z',
		// Reports its counts, so the row shows them instead of the message. The
		// Garmin run above reports none, which is what the API does today.
		items_inserted: 19058,
		items_updated: 10223
	}
];

const isoDay = (offset: number, weekAligned = false) => {
	const date = new Date();
	date.setUTCHours(0, 0, 0, 0);
	date.setUTCDate(date.getUTCDate() - offset);
	// date_trunc('week') is Monday-based; unaligned dates would match no cell.
	if (weekAligned) date.setUTCDate(date.getUTCDate() - ((date.getUTCDay() + 6) % 7));
	return date.toISOString().slice(0, 10);
};

export const makeDataSummary = () => ({
	total_data_points: 51420,
	total_workouts: 63,
	total_sleep_events: 88,
	series_type_counts: {
		heart_rate: 38110,
		steps: 6400,
		oxygen_saturation: 3120,
		respiratory_rate: 1900,
		body_temperature: 980,
		stress_level: 640,
		vo2_max: 210,
		hydration: 40,
		uv_exposure: 20
	},
	workout_type_counts: { running: 31, cycling: 18, swimming: 9, strength_training: 5 },
	by_provider: [
		{
			provider: 'garmin',
			data_points: 44000,
			series_counts: { heart_rate: 38110, steps: 5890 },
			workout_count: 51,
			sleep_count: 60
		},
		{
			provider: 'oura',
			data_points: 7420,
			series_counts: { oxygen_saturation: 3120, respiratory_rate: 1900 },
			workout_count: 12,
			sleep_count: 28
		}
	],
	has_womens_health_data: true
});

/** Which provider delivers what, so the provider filter has something to cut. */
const SERIES_OWNER: Record<string, string> = {
	heart_rate: 'garmin',
	steps: 'garmin',
	vo2_max: 'garmin',
	oxygen_saturation: 'oura',
	sleep_duration: 'oura'
};

const WORKOUT_OWNER: Record<string, string> = {
	running: 'garmin',
	cycling: 'garmin',
	strength_training: 'garmin',
	swimming: 'oura',
	open_water_swimming: 'suunto'
};

/**
 * Relative to today, so the cells land inside the grid the page computes, and
 * covering the whole default window rather than a corner of it. Garmin has a
 * deliberate week-long gap: the thing the heatmap exists to show.
 */
export const makeDataTimeline = (bucket: string, groupBy: string, provider = '') => {
	const weekly = bucket === 'week';
	const stride = weekly ? 7 : 1;
	const count = weekly ? 52 : 90;

	// A wave, so intensity varies instead of every cell landing on one shade.
	const wave = (index: number) => 0.35 + 0.65 * Math.abs(Math.sin(index / 6));
	const owned = (owner: Record<string, string>) => (key: string) =>
		!provider || owner[key] === provider;

	const series = (
		keys: string[],
		metric: string,
		fill: (key: string, index: number, rank: number) => number | null
	) =>
		keys.map((key, rank) => {
			const buckets: [string, number][] = [];
			for (let index = 0; index < count; index += 1) {
				const value = fill(key, index, rank);
				if (value !== null) buckets.push([isoDay(index * stride, weekly), value]);
			}
			return { key, metric, buckets: buckets.reverse() };
		});

	if (groupBy === 'series_type') {
		// Sleep stops arriving partway through: the pattern a per-type heatmap is
		// for, and invisible in a per-provider one.
		const types = Object.keys(SERIES_OWNER).filter(owned(SERIES_OWNER));
		return {
			bucket,
			group_by: groupBy,
			series: series(types, 'data_points', (key, index, rank) => {
				if (key === 'sleep_duration' && index < 20) return null;
				if (key === 'vo2_max' && index % 7 !== 0) return null;
				return Math.round((2400 / (rank + 1)) * wave(index));
			})
		};
	}

	if (groupBy === 'workout_type') {
		const types = Object.keys(WORKOUT_OWNER).filter(owned(WORKOUT_OWNER));
		return {
			bucket,
			group_by: groupBy,
			// Workouts are counted, not sampled, so these are single digits.
			series: series(types, 'workouts', (key, index, rank) => {
				if ((index + rank) % (rank + 2) !== 0) return null;
				return 1 + (index % (3 - Math.min(rank, 2)));
			})
		};
	}

	const providers = ['garmin', 'oura'].filter((key) => !provider || key === provider);
	return {
		bucket,
		group_by: groupBy,
		series: series(providers, 'data_points', (key, index) => {
			if (key === 'garmin')
				return index >= 10 && index <= 16 ? null : Math.round(2100 * wave(index));
			return index % 3 === 0 ? Math.round(420 * wave(index)) : null;
		})
	};
};

/** Model and kind, so the card's device icon has something to vary on. */
const DEVICES: Record<string, { model: string; type: string }> = {
	garmin: { model: 'Forerunner 265', type: 'watch' },
	oura: { model: 'Oura Ring Gen3', type: 'ring' },
	suunto: { model: 'Suunto 9 Peak', type: 'watch' }
};

/**
 * Shaped after what each provider actually delivers, nulls included: Oura
 * reports no heart rate for workouts and strength training has no distance, so
 * the cards have real gaps to render rather than a full row every time.
 */
const WORKOUT_SHAPES = [
	{ type: 'running', minutes: 48, distance: 8200, calories: 512, avgHr: 148, maxHr: 176 },
	{ type: 'cycling', minutes: 92, distance: 41200, calories: 980, avgHr: 139, maxHr: 171 },
	{ type: 'strength_training', minutes: 35, distance: 0, calories: 240, avgHr: 119, maxHr: 158 },
	{ type: 'swimming', minutes: 40, distance: 1500, calories: 310, avgHr: 0, maxHr: 0 },
	// Long enough to finish on the following day, like the real open-water swims:
	// the case where the range needs to say which day it ended on.
	{
		type: 'open_water_swimming',
		minutes: 229,
		distance: 9400,
		calories: 1480,
		avgHr: 131,
		maxHr: 158,
		// 20:30Z is 22:30 in the fixture's +02:00, so it finishes after local midnight.
		startsAt: '20:30'
	}
];

const HR_ZONES = {
	zones: [
		{ zone: 0, seconds: 240, max_bpm: 114 },
		{ zone: 1, seconds: 620, max_bpm: 133 },
		{ zone: 2, seconds: 980, max_bpm: 152 },
		{ zone: 3, seconds: 810, max_bpm: 171 },
		{ zone: 4, seconds: 230, max_bpm: 190 }
	],
	max_hr: 190,
	threshold_hr: 165
};

const POWER_ZONES = {
	zones: [
		{ zone: 0, seconds: 300, max_watts: 138 },
		{ zone: 1, seconds: 900, max_watts: 184 },
		{ zone: 2, seconds: 1800, max_watts: 219 },
		{ zone: 3, seconds: 1400, max_watts: 253 },
		{ zone: 4, seconds: 1120, max_watts: 345 }
	],
	ftp_watts: 230
};

const nullable = (value: number) => (value > 0 ? value : null);

const buildWorkouts = () =>
	Array.from({ length: 23 }, (_, index) => {
		const shape = WORKOUT_SHAPES[index % WORKOUT_SHAPES.length];
		const provider = WORKOUT_OWNER[shape.type];
		const seconds = shape.minutes * 60;
		const start = new Date(`${isoDay(index * 3)}T${shape.startsAt ?? '07:12'}:00.000Z`);

		return {
			id: `w0000000-0000-4000-8000-${String(index).padStart(12, '0')}`,
			type: shape.type,
			name: index % 4 === 0 ? 'Morning session' : null,
			start_time: start.toISOString(),
			end_time: new Date(start.getTime() + seconds * 1000).toISOString(),
			zone_offset: '+02:00',
			duration_seconds: seconds,
			source: {
				provider,
				source: provider,
				device: DEVICES[provider].model,
				device_type: DEVICES[provider].type,
				device_name: DEVICES[provider].model
			},
			entry_source: 'automatic',
			intensity: 'moderate',
			calories_kcal: shape.calories,
			distance_meters: nullable(shape.distance),
			avg_heart_rate_bpm: nullable(shape.avgHr),
			max_heart_rate_bpm: nullable(shape.maxHr),
			heart_rate_min: nullable(shape.avgHr && shape.avgHr - 42),
			avg_pace_sec_per_km:
				shape.distance > 0 ? Math.round((seconds / shape.distance) * 1000) : null,
			elevation_gain_meters: shape.distance > 0 ? 120 : null,
			steps_count: shape.type === 'running' ? 9400 : null,
			average_speed: null,
			max_speed: null,
			average_cadence: shape.type === 'running' ? 168 : null,
			average_watts: shape.type === 'cycling' ? 212 : null,
			max_watts: shape.type === 'cycling' ? 640 : null,
			moving_time_seconds: seconds,
			elev_high: null,
			elev_low: null,
			// Only Whoop and Garmin (from a FIT file) report these, and power only
			// where there is a crank to measure it.
			hr_zones: provider === 'garmin' ? HR_ZONES : null,
			power_zones: provider === 'garmin' && shape.type === 'cycling' ? POWER_ZONES : null,
			segments: null
		};
	});

let WORKOUTS = buildWorkouts();

/** Restores the list `deleteWorkout` mutates, so /__reset gives every test 23. */
export const resetWorkouts = () => {
	WORKOUTS = buildWorkouts();
};

/**
 * Base64 of the record it points at, and `prev_`-prefixed going backwards -
 * the same opaque shape `app/utils/pagination.py` emits. A counter would have
 * hidden any mangling of the real thing on its way through the URL.
 */
const encodeCursor = (id: string, direction: 'next' | 'prev') =>
	(direction === 'prev' ? 'prev_' : '') + btoa(id);

const decodeCursor = (cursor: string) => ({
	id: atob(cursor.replace(/^prev_/, '')),
	backwards: cursor.startsWith('prev_')
});

/** Keyset paging, like the API: the cursor is a position, not a page number. */
/** What the totals endpoint adds up: every workout `makeWorkouts` would page through. */
export const workoutTotals = (query: URLSearchParams) => {
	const all = makeWorkouts(new URLSearchParams({ ...Object.fromEntries(query), limit: '100000' }));
	const sum = (pick: (workout: (typeof all.data)[number]) => number | null) =>
		all.data.reduce((total, workout) => total + (pick(workout) ?? 0), 0);
	return {
		count: all.data.length,
		duration_seconds: sum((workout) => workout.duration_seconds),
		calories_kcal: sum((workout) => workout.calories_kcal),
		distance_meters: sum((workout) => workout.distance_meters)
	};
};

export const makeWorkouts = (query: URLSearchParams) => {
	const provider = query.get('provider') ?? '';
	const type = query.get('type') ?? '';
	const limit = Number(query.get('limit') ?? 50);
	const start = new Date(query.get('start_date') ?? 0).getTime();
	const end = new Date(query.get('end_date') ?? 0).getTime();

	// Suunto is the lowest-ranked source here, so it stands in for the copy a
	// higher-priority provider already recorded. The real endpoint matches by
	// overlap in time, which these evenly spaced fixtures never produce.
	const topSourceOnly = query.get('source_selection') === 'per_session';

	const matching = WORKOUTS.filter((workout) => {
		const at = new Date(workout.start_time).getTime();
		if (at < start || at >= end) return false;
		if (provider && workout.source.provider !== provider) return false;
		if (topSourceOnly && workout.source.provider === 'suunto') return false;
		return !type || workout.type === type;
	});

	const cursor = query.get('cursor');
	const { id, backwards } = cursor ? decodeCursor(cursor) : { id: '', backwards: false };
	const found = cursor ? matching.findIndex((workout) => workout.id === id) : -1;

	// Cursor handling mirrors event_record_service.get_workouts line for line,
	// quirk included: going backwards, `has_more` means "records exist before this
	// page" and the same flag gates next_cursor - so page one reached by a prev_
	// cursor comes back with neither cursor and strands the reader.
	const offset = backwards ? Math.max(found - limit, 0) : found + 1;
	const hasMore = backwards ? found > limit : offset + limit < matching.length;
	const data = matching.slice(offset, offset + limit);

	const previous = cursor && data.length && (!backwards || hasMore);

	return {
		data,
		pagination: {
			next_cursor: hasMore && data.length ? encodeCursor(data[data.length - 1].id, 'next') : null,
			previous_cursor: previous ? encodeCursor(data[0].id, 'prev') : null,
			has_more: hasMore,
			total_count: matching.length
		}
	};
};

/** Mutates the shared list, like the API does: the next page load must agree. */
export const deleteWorkout = (id: string) => {
	const index = WORKOUTS.findIndex((workout) => workout.id === id);
	if (index === -1) return false;
	WORKOUTS.splice(index, 1);
	return true;
};

const STEP_MS: Record<string, number> = {
	raw: 60_000,
	'1min': 60_000,
	'5min': 300_000,
	'15min': 900_000,
	'1hour': 3_600_000
};

/**
 * A plausible curve rather than noise: a warm-up, two efforts and a cool-down,
 * so the chart has a shape to read and the zone bands have something to band.
 */
const heartRateAt = (fraction: number) =>
	Math.round(112 + 46 * Math.sin(fraction * Math.PI) + 14 * Math.sin(fraction * Math.PI * 6));

export const makeTimeseries = (query: URLSearchParams) => {
	const types = query.getAll('types');
	const start = new Date(query.get('start_time') ?? 0).getTime();
	const end = new Date(query.get('end_time') ?? 0).getTime();
	const step = STEP_MS[query.get('resolution') ?? 'raw'] ?? 60_000;

	const workout = WORKOUTS.find((entry) => new Date(entry.start_time).getTime() === start);
	const data: Record<string, unknown>[] = [];

	for (let at = start; at <= end && data.length < 2000; at += step) {
		const fraction = (at - start) / Math.max(end - start, 1);

		// A whole day asks for movement rather than a session's sensors, and the
		// daily totals ride the same endpoint - the chart has to drop those.
		if (types.includes('steps')) {
			data.push({
				timestamp: new Date(at).toISOString(),
				zone_offset: '+02:00',
				source: { provider: 'garmin', device: 'Forerunner 265', device_name: 'Forerunner 265' },
				is_daily_total: false,
				type: 'steps',
				value: Math.round(40 + 90 * Math.abs(Math.sin(fraction * Math.PI * 4))),
				unit: 'count'
			});
		}

		const sample = {
			timestamp: new Date(at).toISOString(),
			zone_offset: '+02:00',
			source: {
				provider: workout?.source.provider ?? 'garmin',
				device: workout?.source.device ?? null,
				device_name: workout?.source.device_name ?? null
			},
			is_daily_total: false
		};

		// Activity asks over a whole day, where no workout starts the window.
		if (types.includes('heart_rate') && (workout?.avg_heart_rate_bpm || types.includes('steps'))) {
			data.push({ ...sample, type: 'heart_rate', value: heartRateAt(fraction), unit: 'bpm' });
		}
		// Only the bike reports power, so only its card gets a second line.
		if (types.includes('power') && workout?.average_watts) {
			data.push({
				...sample,
				type: 'power',
				value: Math.round(150 + 120 * Math.abs(Math.sin(fraction * Math.PI * 3))),
				unit: 'watts'
			});
		}
	}

	// A second device in the same window, so the chart has to keep the two curves
	// apart rather than sawing between them. Only the run, so other cards stay clean.
	if (types.includes('heart_rate') && workout?.type === 'running') {
		for (let at = start; at <= end; at += step * 2) {
			const fraction = (at - start) / Math.max(end - start, 1);
			data.push({
				timestamp: new Date(at).toISOString(),
				zone_offset: '+02:00',
				source: { provider: 'apple', device: 'Watch7,1', device_name: 'Apple Watch' },
				is_daily_total: false,
				type: 'heart_rate',
				value: heartRateAt(fraction) - 9,
				unit: 'bpm'
			});
		}
	}

	return { data, pagination: { has_more: false, total_count: data.length } };
};

/**
 * Oura reports stage intervals, Suunto only the per-stage minutes - the split
 * the cards have to render differently. Naps every fifth night.
 */
const SLEEP_SHAPES = [
	{ provider: 'oura', asleep: 25_500, inBed: 27_600, efficiency: 92, intervals: true },
	{ provider: 'suunto', asleep: 21_000, inBed: 24_300, efficiency: 86, intervals: false }
];

const STAGE_CYCLE: StageName[] = ['awake', 'light', 'deep', 'light', 'rem'];
type StageName = 'awake' | 'light' | 'deep' | 'rem';

const stageMinutes = (asleep: number) => ({
	awake_minutes: Math.round((asleep * 0.06) / 60),
	light_minutes: Math.round((asleep * 0.52) / 60),
	deep_minutes: Math.round((asleep * 0.21) / 60),
	rem_minutes: Math.round((asleep * 0.21) / 60)
});

/** Cycles of the real shape: light, deep, light, REM, with brief wakings. */
function stageIntervals(start: number, seconds: number) {
	const out: { stage: StageName; start_time: string; end_time: string }[] = [];
	let at = start;
	const step = Math.floor(seconds / 20);

	for (let index = 0; index < 20; index += 1) {
		const stage = STAGE_CYCLE[index % STAGE_CYCLE.length];
		const length = stage === 'awake' ? Math.round(step / 4) : step;
		out.push({
			stage,
			start_time: new Date(at).toISOString(),
			end_time: new Date(at + length * 1000).toISOString()
		});
		at += length * 1000;
	}

	return out;
}

const buildSleep = () =>
	Array.from({ length: 17 }, (_, index) => {
		const shape = SLEEP_SHAPES[index % SLEEP_SHAPES.length];
		const isNap = index % 5 === 4;
		const inBed = isNap ? 4200 : shape.inBed;
		const asleep = isNap ? 3600 : shape.asleep;
		// Nights start the evening before; naps sit in the afternoon.
		const start = new Date(`${isoDay(index * 2 + 1)}T${isNap ? '13:20' : '22:40'}:00.000Z`);

		return {
			id: `s0000000-0000-4000-8000-${String(index).padStart(12, '0')}`,
			start_time: start.toISOString(),
			end_time: new Date(start.getTime() + inBed * 1000).toISOString(),
			zone_offset: '+02:00',
			source: {
				provider: shape.provider,
				source: shape.provider,
				device: DEVICES[shape.provider].model,
				device_type: DEVICES[shape.provider].type,
				device_name: DEVICES[shape.provider].model
			},
			duration_seconds: inBed,
			sleep_duration_seconds: asleep,
			time_in_bed_seconds: inBed,
			efficiency_percent: shape.efficiency,
			stages: stageMinutes(asleep),
			sleep_stage_intervals: shape.intervals ? stageIntervals(start.getTime(), asleep) : null,
			is_nap: isNap
		};
	});

let SLEEP = buildSleep();

/** Restores the list `deleteSleep` mutates, so /__reset gives every test 17. */
export const resetSleep = () => {
	SLEEP = buildSleep();
};

export const deleteSleep = (id: string) => {
	const index = SLEEP.findIndex((session) => session.id === id);
	if (index === -1) return false;
	SLEEP.splice(index, 1);
	return true;
};

/** Keyset paging and the same cursor shape as the workouts list. */
/** What the totals endpoint adds up: every session `makeSleep` would page through. */
export const sleepTotals = (query: URLSearchParams) => {
	const all = makeSleep(
		new URLSearchParams({ ...Object.fromEntries(query), limit: '100000' })
	).data;
	const efficiencies = all.flatMap((s) =>
		s.efficiency_percent == null ? [] : [s.efficiency_percent]
	);
	return {
		count: all.length,
		naps: all.filter((s) => s.is_nap).length,
		sleep_duration_seconds: all.reduce((sum, s) => sum + (s.sleep_duration_seconds ?? 0), 0),
		time_in_bed_seconds: all.reduce(
			(sum, s) => sum + (s.time_in_bed_seconds ?? s.duration_seconds),
			0
		),
		avg_efficiency_percent: efficiencies.length
			? efficiencies.reduce((sum, value) => sum + value, 0) / efficiencies.length
			: null
	};
};

export const makeSleep = (query: URLSearchParams) => {
	const provider = query.get('provider') ?? '';
	const limit = Number(query.get('limit') ?? 50);
	const start = new Date(query.get('start_date') ?? 0).getTime();
	const end = new Date(query.get('end_date') ?? 0).getTime();
	const withStages = query.getAll('include').includes('stages');

	const nap = query.get('is_nap');

	let matching = SLEEP.filter((session) => {
		const at = new Date(session.start_time).getTime();
		if (at < start || at >= end) return false;
		// Unset is both, as on the real endpoint.
		if (nap !== null && session.is_nap !== (nap === 'true')) return false;
		return !provider || session.source.provider === provider;
	});

	// Oura outranks Suunto in the default priority order, so the winning source
	// per night is the Oura one wherever both reported.
	if (query.get('source_selection') === 'per_session') {
		matching = matching.filter((session) => session.source.provider === 'oura');
	}

	const cursor = query.get('cursor');
	const { id, backwards } = cursor ? decodeCursor(cursor) : { id: '', backwards: false };
	const found = cursor ? matching.findIndex((session) => session.id === id) : -1;

	const offset = backwards ? Math.max(found - limit, 0) : found + 1;
	const hasMore = backwards ? found > limit : offset + limit < matching.length;
	const data = matching.slice(offset, offset + limit).map((session) => ({
		...session,
		sleep_stage_intervals: withStages ? session.sleep_stage_intervals : null
	}));

	const previous = cursor && data.length && (!backwards || hasMore);

	return {
		data,
		pagination: {
			next_cursor: hasMore && data.length ? encodeCursor(data[data.length - 1].id, 'next') : null,
			previous_cursor: previous ? encodeCursor(data[0].id, 'prev') : null,
			has_more: hasMore,
			total_count: matching.length
		}
	};
};

/** What `/events/workouts/types` answers: the types this user actually has. */
export const workoutTypes = () => [...new Set(WORKOUTS.map((workout) => workout.type))].sort();

/**
 * One row a day, newest first, as the endpoint answers after keeping the
 * highest-priority source per date. A few gaps, because a day nobody wore the
 * watch is the thing an admin is usually looking for.
 */
const buildActivity = () =>
	Array.from({ length: 24 }, (_, index) => index)
		.filter((index) => index % 7 !== 3)
		.map((index) => {
			const provider = index % 3 === 0 ? 'oura' : 'garmin';
			const steps = 5200 + ((index * 1373) % 7400);

			return {
				date: isoDay(index),
				source: {
					provider,
					source: provider,
					device: DEVICES[provider].model,
					device_type: DEVICES[provider].type,
					device_name: DEVICES[provider].model
				},
				steps,
				distance_meters: Math.round(steps * 0.72),
				floors_climbed: index % 4 === 0 ? 8 + (index % 5) : null,
				elevation_meters: index % 4 === 0 ? 24 + index : null,
				active_calories_kcal: Math.round(steps * 0.042),
				total_calories_kcal: 1650 + Math.round(steps * 0.042),
				active_minutes: 40 + (index % 50),
				sedentary_minutes: 600 - (index % 90),
				intensity_minutes:
					provider === 'garmin'
						? { light: 30 + (index % 20), moderate: 12 + (index % 9), vigorous: index % 7 }
						: null,
				heart_rate: { avg_bpm: 62 + (index % 9), max_bpm: 141 + (index % 20), min_bpm: 48 }
			};
		});

let ACTIVITY = buildActivity();

export const resetActivity = () => {
	ACTIVITY = buildActivity();
};

/** What the totals endpoint adds up: every day `makeActivity` would page through. */
export const activityTotals = (query: URLSearchParams) => {
	const days = makeActivity(
		new URLSearchParams({ ...Object.fromEntries(query), limit: '100000' })
	).data;
	const steps = days.flatMap((day) => (day.steps == null ? [] : [day.steps]));
	return {
		days: days.length,
		steps: steps.reduce((sum, value) => sum + value, 0),
		distance_meters: days.reduce((sum, day) => sum + (day.distance_meters ?? 0), 0),
		active_calories_kcal: days.reduce((sum, day) => sum + (day.active_calories_kcal ?? 0), 0),
		avg_steps: steps.length ? Math.round(steps.reduce((sum, v) => sum + v, 0) / steps.length) : null
	};
};

/** Keyset paging and the same cursor shape as the other lists. */
export const makeActivity = (query: URLSearchParams) => {
	const limit = Number(query.get('limit') ?? 50);
	const start = new Date(query.get('start_date') ?? 0).getTime();
	const end = new Date(query.get('end_date') ?? 0).getTime();

	const matching = ACTIVITY.filter((day) => {
		const at = new Date(`${day.date}T12:00:00Z`).getTime();
		return at >= start && at < end;
	});

	const cursor = query.get('cursor');
	const { id, backwards } = cursor ? decodeCursor(cursor) : { id: '', backwards: false };
	const found = cursor ? matching.findIndex((day) => day.date === id) : -1;

	const offset = backwards ? Math.max(found - limit, 0) : found + 1;
	const hasMore = backwards ? found > limit : offset + limit < matching.length;
	const data = matching.slice(offset, offset + limit);
	const previous = cursor && data.length && (!backwards || hasMore);

	return {
		data,
		pagination: {
			next_cursor: hasMore && data.length ? encodeCursor(data[data.length - 1].date, 'next') : null,
			previous_cursor: previous ? encodeCursor(data[0].date, 'prev') : null,
			has_more: hasMore,
			// Faithful to the endpoint: it builds Pagination without a count, so the
			// bar has no last page to name and must not invent one.
			total_count: null
		}
	};
};

/**
 * Mirrors `DataSourceListResponse`: the shapes the backend actually stores. Garmin
 * keeps dailies on an account-level source with no model, Apple names a device
 * after its owner, and a Health Connect app only gives its package name.
 */
export const makeDataSources = () => {
	const items = [
		{
			provider: 'apple',
			device_model: 'Watch6,2',
			device_name: 'Apple Watch Series 6 44mm (GPS)',
			device_type: 'watch',
			source: "Kuba's Apple Watch",
			software_version: '26.2'
		},
		{
			provider: 'garmin',
			device_model: null,
			device_name: null,
			device_type: null,
			source: 'garmin',
			software_version: null
		},
		{
			provider: 'oura',
			device_model: null,
			device_name: null,
			device_type: 'ring',
			source: 'oura',
			software_version: null
		},
		{
			provider: 'garmin',
			device_model: 'Garmin fenix 8',
			device_name: 'Garmin fenix 8',
			device_type: 'watch',
			source: 'garmin',
			software_version: null
		},
		{
			provider: 'health_connect',
			device_model: null,
			device_name: null,
			device_type: null,
			source: 'com.google.android.apps.fitness.persistence.background.sync',
			software_version: null
		}
	].map((entry, index) => ({
		id: `00000000-0000-4000-9000-${String(index + 1).padStart(12, '0')}`,
		user_id: '00000000-0000-4000-8000-000000000007',
		user_connection_id: null,
		original_source_name: null,
		display_name: null,
		...entry
	}));
	return { items, total: items.length };
};

/** Mirrors `BodySummary`, including the nulls: this user was never weighed for
 *  body fat, and nothing was measured recently enough to be `latest`. */
export const makeBody = () => ({
	source: {
		provider: 'garmin',
		source: 'garmin',
		device: DEVICES.garmin.model,
		device_type: DEVICES.garmin.type,
		device_name: DEVICES.garmin.model
	},
	slow_changing: {
		weight_kg: 74.3,
		height_cm: 181,
		body_fat_percent: null,
		muscle_mass_kg: 59.4,
		bmi: 22.7,
		age: 34
	},
	averaged: {
		period_days: 7,
		resting_heart_rate_bpm: 54,
		avg_hrv_sdnn_ms: null,
		avg_hrv_rmssd_ms: 41.8,
		period_start: `${isoDay(7)}T00:00:00Z`,
		period_end: `${isoDay(0)}T00:00:00Z`
	},
	latest: {
		body_temperature_celsius: null,
		body_temperature_measured_at: null,
		skin_temperature_celsius: null,
		skin_temperature_measured_at: null,
		blood_pressure: null,
		blood_pressure_measured_at: null
	}
});

const VITAL_SHAPES: Record<string, { unit: string; base: number; swing: number; perDay: number }> =
	{
		resting_heart_rate: { unit: 'bpm', base: 54, swing: 5, perDay: 1 },
		// Dozens a day, which is why the trend has to average before it draws.
		heart_rate_variability_rmssd: { unit: 'ms', base: 42, swing: 9, perDay: 24 },
		oxygen_saturation: { unit: 'percent', base: 96, swing: 2, perDay: 1 },
		// One reading only, so it has no line to draw and must not claim one.
		weight: { unit: 'kg', base: 74.3, swing: 0, perDay: 0 }
	};

/** Daily-ish vitals across the window, so the trends have something to average. */
export const makeVitals = (query: URLSearchParams) => {
	const types = query.getAll('types');
	const start = new Date(query.get('start_time') ?? 0).getTime();
	const end = new Date(query.get('end_time') ?? 0).getTime();
	const days = Math.max(Math.round((end - start) / 86_400_000), 1);

	const data: Record<string, unknown>[] = [];

	for (const [type, shape] of Object.entries(VITAL_SHAPES)) {
		if (!types.includes(type)) continue;

		const readings = shape.perDay === 0 ? 1 : days * shape.perDay;
		for (let index = 0; index < readings && data.length < 4000; index += 1) {
			data.push({
				timestamp: new Date(start + (index / readings) * (end - start)).toISOString(),
				zone_offset: '+02:00',
				source: { provider: 'garmin', device: 'Forerunner 265', device_name: 'Forerunner 265' },
				is_daily_total: false,
				type,
				value:
					Math.round((shape.base + shape.swing * Math.sin(index / (shape.perDay * 3 || 3))) * 10) /
					10,
				unit: shape.unit
			});
		}
	}

	return { data, pagination: { has_more: false, total_count: data.length } };
};

/**
 * Health scores as the real table holds them: the same night scored by two
 * providers, a category whose readable score hides in a component, and one
 * provider that scores through the day instead of once.
 */
const SCORE_SHAPES = [
	{ category: 'sleep', provider: 'oura', perDay: 1, base: 82, swing: 10 },
	{ category: 'sleep', provider: 'internal', perDay: 1, base: 76, swing: 12 },
	{ category: 'readiness', provider: 'oura', perDay: 1, base: 74, swing: 16 },
	{ category: 'activity', provider: 'oura', perDay: 1, base: 88, swing: 8 },
	// Suunto's stress-recovery stream: many a day, each with a rating.
	{ category: 'recovery', provider: 'suunto', perDay: 8, base: 48, swing: 26 },
	// The odd one: `value` is the HRV coefficient of variation, and the 0-100
	// score sits in `components.resilience_score`.
	{ category: 'resilience', provider: 'internal', perDay: 1, base: 0, swing: 0 }
] as const;

const STRESS_STATES = ['Relaxing', 'Active', 'Passive', 'Stressful'];

const SCORE_COMPONENTS: Record<string, string[]> = {
	'sleep:oura': ['total_sleep', 'efficiency', 'restfulness', 'timing'],
	'sleep:internal': ['duration', 'stages', 'consistency', 'interruptions'],
	'readiness:oura': ['hrv_balance', 'resting_heart_rate', 'previous_night'],
	'activity:oura': ['stay_active', 'move_every_hour', 'training_volume']
};

/** Smooth, the way seven days of HRV variability actually move. */
const resilienceScore = (day: number) => Math.round(74 + 16 * Math.sin(day / 4));

const buildScores = () => {
	const rows: Record<string, unknown>[] = [];

	// A hundred and ten days: longer than the ninety-day range preset, so a test
	// can tell "All time" from it by the number of days the bar counts.
	for (let day = 0; day < 110; day += 1) {
		for (const shape of SCORE_SHAPES) {
			for (let index = 0; index < shape.perDay; index += 1) {
				const step = day * 7 + index * 3;
				const hour = shape.perDay === 1 ? 2 : 1 + index * 2;
				// A daily swing plus a within-day one, so a stream's mean moves from day
				// to day instead of averaging out to the same number every time.
				const value = Math.round(
					shape.base +
						shape.swing * Math.sin(day / 3) +
						(shape.perDay > 1 ? 24 * Math.sin(index) : 0)
				);

				const key = `${shape.category}:${shape.provider}`;
				const components: Record<string, unknown> = Object.fromEntries(
					(SCORE_COMPONENTS[key] ?? []).map((name, position) => [
						name,
						{ value: Math.min(100, value + position * 4), qualifier: null }
					])
				);

				if (shape.category === 'recovery') {
					components.stress_state = {
						value: step % 4,
						qualifier: STRESS_STATES[step % STRESS_STATES.length]
					};
				}

				rows.push({
					id: `score-${day}-${shape.category}-${shape.provider}-${index}`,
					category: shape.category,
					provider: shape.provider,
					// A resilience row stores variability here, not a score: 0.157 shown
					// as the score would be wrong by a factor of five hundred.
					// A resilience row stores the HRV coefficient of variation here; the
					// readable score is derived from it, so the fixture derives it the
					// same way round rather than inventing two unrelated numbers.
					value:
						shape.category === 'resilience'
							? Number(((40 - resilienceScore(day) * 0.33) / 100).toFixed(3))
							: value,
					qualifier: shape.category === 'recovery' ? STRESS_STATES[step % 4] : null,
					recorded_at: `${isoDay(day)}T${String(hour).padStart(2, '0')}:00:00Z`,
					// Never filled in practice, whatever the schema allows.
					zone_offset: null,
					components:
						shape.category === 'resilience'
							? {
									metric_type: { value: null, qualifier: 'RMSSD' },
									days_counted: { value: 7, qualifier: null },
									resilience_score: { value: resilienceScore(day), qualifier: null }
								}
							: components,
					event_record_id: null,
					data_source_id: null
				});
			}
		}
	}

	return rows.sort((left, right) =>
		String(right.recorded_at).localeCompare(String(left.recorded_at))
	);
};

let SCORES = buildScores();

/** Rebuilt between tests: a run that crosses midnight UTC would otherwise count one day too many. */
export const resetScores = () => {
	SCORES = buildScores();
};

/** Offset paging with a real count - the one list endpoint that has both. */
export const makeScores = (query: URLSearchParams) => {
	const bound = (raw: string | null, fallback: number) =>
		new Date(raw && raw !== '0' ? raw : fallback).getTime();

	const start = bound(query.get('start_date'), 0);
	const end = bound(query.get('end_date'), Date.now() + 86_400_000);
	const category = query.get('category');

	const matched = SCORES.filter((row) => {
		const at = new Date(String(row.recorded_at)).getTime();
		return at >= start && at < end && (!category || row.category === category);
	});

	const limit = Number(query.get('limit') ?? 50);
	const offset = Number(query.get('offset') ?? 0);
	const data = matched.slice(offset, offset + limit);

	return {
		data,
		pagination: { total_count: matched.length, has_more: offset + data.length < matched.length },
		metadata: { sample_count: data.length }
	};
};

/**
 * Menstrual cycles, chained so each one ends where the next begins, with the
 * newest still running and one ahead of it predicted. The columns are the
 * unified ones, which is why the provider here is Oura: nothing about the shape
 * belongs to whoever sent it.
 */
const buildCycles = () => {
	const lengths = Array.from({ length: 14 }, (_, index) => 26 + ((index * 3) % 5));
	let back = 0;

	const cycles = lengths.map((cycleLength, index) => {
		if (index > 0) back += cycleLength;
		const start = isoDay(12 + back);
		const fertileStart = cycleLength - 18;
		const running = index === 0;

		return {
			id: `cycle-${index}`,
			start_time: `${start}T00:00:00Z`,
			end_time: `${isoDay(12 + back - cycleLength)}T00:00:00Z`,
			zone_offset: null,
			source: {
				provider: 'oura',
				source: 'oura',
				device: null,
				device_type: 'ring',
				device_name: null
			},
			current_phase: running ? 3 : 4,
			current_phase_type: running ? 'ovulation' : 'luteal',
			day_in_cycle: running ? 13 : cycleLength,
			cycle_length: cycleLength,
			predicted_cycle_length: cycleLength,
			is_predicted_cycle: false,
			period_length: 4 + (index % 3),
			length_of_current_phase: running ? 6 : cycleLength - (fertileStart + 6) + 1,
			days_until_next_phase: running ? 1 : 0,
			fertile_window_start: fertileStart,
			length_of_fertile_window: 6,
			last_updated_at: `${isoDay(running ? 0 : 12 + back - cycleLength)}T06:00:00Z`,
			// Not every cycle's length is the person's own word for it.
			has_specified_cycle_length: index % 4 !== 0,
			has_specified_period_length: true,
			pregnancy_snapshot: null
		};
	});

	// The cycle after the newest: a forecast, so no day in it and no measured
	// length - only the one the provider expects.
	const next = {
		...cycles[0],
		id: 'cycle-next',
		start_time: cycles[0].end_time,
		end_time: `${isoDay(12 - lengths[0] - 28)}T00:00:00Z`,
		current_phase: null,
		current_phase_type: null,
		day_in_cycle: null,
		cycle_length: null,
		predicted_cycle_length: 28,
		is_predicted_cycle: true,
		length_of_current_phase: null,
		days_until_next_phase: null,
		has_specified_cycle_length: false
	};

	return [next, ...cycles];
};

let CYCLES = buildCycles();

export const resetCycles = () => {
	CYCLES = buildCycles();
};

export const deleteCycle = (id: string) => {
	const index = CYCLES.findIndex((cycle) => cycle.id === id);
	if (index === -1) return false;
	CYCLES.splice(index, 1);
	return true;
};

/**
 * Keyset paging, and faithfully **no upper bound**: the endpoint drops
 * `end_datetime` because a cycle running now ends in the future.
 */
export const makeCycles = (query: URLSearchParams) => {
	const limit = Number(query.get('limit') ?? 50);
	const start = new Date(query.get('start_date') ?? 0).getTime();
	const matching = CYCLES.filter((cycle) => new Date(cycle.start_time).getTime() >= start);

	const cursor = query.get('cursor');
	const { id, backwards } = cursor ? decodeCursor(cursor) : { id: '', backwards: false };
	const found = cursor ? matching.findIndex((cycle) => cycle.id === id) : -1;

	const offset = backwards ? Math.max(found - limit, 0) : found + 1;
	const hasMore = backwards ? found > limit : offset + limit < matching.length;
	const data = matching.slice(offset, offset + limit);
	const previous = cursor && data.length && (!backwards || hasMore);

	return {
		data,
		pagination: {
			next_cursor: hasMore && data.length ? encodeCursor(data[data.length - 1].id, 'next') : null,
			previous_cursor: previous ? encodeCursor(data[0].id, 'prev') : null,
			has_more: hasMore,
			total_count: matching.length
		}
	};
};

/**
 * Mirrors `SystemInfoResponse`. The numbers are deliberately large: the tiles
 * compact anything past a thousand, and a fixture in the hundreds would never
 * exercise it.
 */
export const makeSystemInfo = () => ({
	total_users: { count: 1247 },
	active_conn: { count: 902 },
	// Both approximate in the real thing - a cached count with a planner estimate
	// behind it, and the archive count straight from planner statistics.
	data_points: { count: 1_452_310, archived: 318_004, aggregated: 266_000 },
	event_records: { count: 20_418, workouts: 8432, sleep: 11_766, menstrual_cycles: 220 },
	connections_coverage: {
		users_with_active: 902,
		users_with_multi_active: 214,
		top_providers: [
			{ provider: 'garmin', count: 480 },
			{ provider: 'oura', count: 265 },
			{ provider: 'whoop', count: 112 },
			{ provider: 'suunto', count: 45 }
		]
	}
});

/**
 * Mirrors `CoverageResponse`. Trimmed but shaped like the real thing: every
 * layer present, a metric with a unit, and one capability only a single
 * provider can deliver.
 */
export const makeCoverage = () => ({
	providers: [...PROVIDERS].sort(),
	timeseries: [
		{
			name: 'Heart & Cardiovascular',
			metrics: [
				{
					code: 'heart_rate',
					unit: 'bpm',
					description: 'Beats per minute, however the device sampled them.',
					providers: ['garmin', 'oura', 'suunto']
				},
				{
					code: 'heart_rate_variability_rmssd',
					unit: 'ms',
					description: '',
					providers: ['garmin', 'oura']
				}
			]
		},
		{
			name: 'Body Composition',
			metrics: [
				{ code: 'weight', unit: 'kg', description: '', providers: ['garmin', 'whoop'] },
				// The only provider for this one, which is a dependency worth seeing.
				{ code: 'bone_mass', unit: 'kg', description: '', providers: ['garmin'] }
			]
		}
	],
	workout_fields: [
		{ code: 'average_cadence', providers: ['garmin', 'suunto'] },
		{ code: 'total_distance', providers: ['garmin', 'oura', 'suunto', 'whoop'] }
	],
	sleep_fields: [{ code: 'deep_sleep_seconds', providers: ['garmin', 'oura'] }],
	menstrual_cycle_fields: [{ code: 'cycle_length', providers: ['garmin'] }],
	health_scores: [{ code: 'sleep', description: '', providers: ['garmin', 'oura', 'whoop'] }]
});

/** Mirrors `EventTypeResponse`: a flat list where a group carries its children. */
export const makeEventTypes = () => [
	{ name: 'connection.created', description: 'A user linked a provider.', child_events: null },
	{ name: 'connection.revoked', description: 'A user unlinked a provider.', child_events: null },
	{ name: 'sync.completed', description: 'A sync run finished.', child_events: null },
	{ name: 'workout.created', description: 'A workout was stored.', child_events: null },
	{ name: 'sleep.created', description: 'A sleep session was stored.', child_events: null },
	{
		name: 'heart_rate.created',
		description: 'Any heart-rate series arrived.',
		child_events: [
			'series.heart_rate',
			'series.resting_heart_rate',
			'series.heart_rate_recovery_one_minute'
		]
	},
	{ name: 'series.heart_rate', description: 'Intraday heart rate.', child_events: null },
	{ name: 'series.resting_heart_rate', description: 'Resting heart rate.', child_events: null },
	{
		name: 'series.heart_rate_recovery_one_minute',
		description: 'One of the longest names the catalogue actually carries.',
		child_events: null
	}
];

const buildSubscriptions = () => [
	{
		id: 'ep_live',
		url: 'https://api.acme.test/hooks/openwearables',
		description: 'Production listener',
		filter_types: ['workout.created', 'sleep.created', 'series.heart_rate'],
		user_id: null
	},
	{
		id: 'ep_bare',
		url: 'https://hooks.example.test/all',
		description: null,
		filter_types: [],
		user_id: '00000000-0000-4000-8000-000000000007'
	}
];

let SUBSCRIPTIONS = buildSubscriptions();

export const resetWebhooks = () => {
	SUBSCRIPTIONS = buildSubscriptions();
};

export const listSubscriptions = () => SUBSCRIPTIONS;

export const createSubscription = (body: Record<string, unknown>) => {
	const created = {
		id: `ep_${SUBSCRIPTIONS.length + 1}`,
		url: String(body.url ?? ''),
		description: (body.description as string) ?? null,
		filter_types: (body.filter_types as string[]) ?? [],
		user_id: (body.user_id as string) ?? null
	};
	SUBSCRIPTIONS.unshift(created);
	return created;
};

export const updateSubscription = (id: string, body: Record<string, unknown>) => {
	const found = SUBSCRIPTIONS.find((entry) => entry.id === id);
	if (!found) return null;
	Object.assign(found, {
		url: String(body.url ?? found.url),
		description: (body.description as string) ?? null,
		filter_types: (body.filter_types as string[]) ?? [],
		user_id: (body.user_id as string) ?? null
	});
	return found;
};

export const deleteSubscription = (id: string) => {
	const index = SUBSCRIPTIONS.findIndex((entry) => entry.id === id);
	if (index === -1) return false;
	SUBSCRIPTIONS.splice(index, 1);
	return true;
};

/** Svix keeps one signing secret per endpoint; a fictional one, but shaped like the real `whsec_` key. */
export const signingSecretFor = (id: string) =>
	SUBSCRIPTIONS.some((entry) => entry.id === id)
		? { key: `whsec_e2e_${id}_not_a_real_secret` }
		: null;

/**
 * Delivery attempts, faithful to what Svix 2.x actually returns: the response
 * body and the event payload are behind a `with_content` flag the backend does
 * not set, so they arrive **empty** however the delivery went.
 */
const buildDeliveries = () =>
	// More than one page of twenty, so stepping through them is exercised.
	Array.from({ length: 45 }, (_, index) => {
		const failed = index % 5 === 2;
		return {
			id: `atmpt_${index}`,
			endpointId: 'ep_live',
			msgId: `msg_${index}`,
			url: 'https://api.acme.test/hooks/openwearables',
			// Empty, as the live service returns it today.
			response: index === 0 ? '{"ok":true}' : '',
			responseStatusCode: failed ? 500 : 200,
			responseDurationMs: 40 + index * 7,
			status: failed ? 2 : 0,
			statusText: failed ? 'Internal Server Error' : null,
			triggerType: failed ? 1 : 0,
			timestamp: new Date(Date.now() - index * 3_600_000).toISOString(),
			msg: {
				id: `msg_${index}`,
				eventType: index % 3 === 0 ? 'workout.created' : 'series.heart_rate',
				eventId: null,
				timestamp: new Date(Date.now() - index * 3_600_000).toISOString(),
				payload: index === 0 ? { event: 'workout.created', user_id: 'abc' } : {}
			}
		};
	});

export const makeDeliveries = (query: URLSearchParams) => {
	const status = query.get('status');
	const types = query.getAll('event_types');

	const matching = buildDeliveries().filter((attempt) => {
		if (status !== null && String(attempt.status) !== status) return false;
		return types.length === 0 || types.includes(attempt.msg.eventType);
	});

	const limit = Number(query.get('limit') ?? 20);
	const from = Number(query.get('iterator') ?? 0);
	const data = matching.slice(from, from + limit);
	const done = from + limit >= matching.length;

	return {
		data,
		done,
		iterator: done ? null : String(from + limit),
		// Svix hands one out going back too, so the mock does: without it the
		// back arrow would test as dead when the real thing is not.
		prevIterator: from > 0 ? String(Math.max(from - limit, 0)) : null
	};
};

// ---------------------------------------------------------------- settings --

const buildApiKeys = () => [
	{
		id: 'key_1',
		name: 'Production backend',
		key_prefix: 'ow_live_9f2a',
		created_at: '2026-09-01T09:00:00Z'
	}
];

const buildApplications = () => [
	{
		id: 'app_row_1',
		app_id: 'app_7c1d9d49dd0b2893',
		name: 'Fieldwork iOS',
		created_at: '2026-08-14T09:00:00Z'
	}
];

const buildPriorities = () => ({
	providers: PROVIDERS.map((provider, index) => ({ provider, priority: index + 1 })),
	deviceTypes: ['watch', 'ring', 'band', 'phone'].map((device_type, index) => ({
		device_type,
		priority: index + 1
	}))
});

const buildDevelopers = () => [
	DEVELOPER,
	{
		id: '00000000-0000-4000-8000-000000000002',
		email: 'colleague@example.com',
		first_name: 'Ada',
		last_name: 'Lovelace',
		created_at: '2026-02-03T00:00:00Z'
	}
];

/** One live invitation, one that has lapsed, one already accepted. */
const buildInvitations = () => [
	{
		id: 'inv_open',
		email: 'new.hire@example.com',
		token: 'tok-open',
		status: 'sent',
		expires_at: '2099-01-01T00:00:00Z',
		created_at: '2026-09-20T00:00:00Z'
	},
	{
		id: 'inv_lapsed',
		email: 'never.replied@example.com',
		token: 'tok-lapsed',
		status: 'sent',
		expires_at: '2026-01-01T00:00:00Z',
		created_at: '2025-12-01T00:00:00Z'
	},
	{
		id: 'inv_done',
		email: 'colleague@example.com',
		token: 'tok-done',
		status: 'accepted',
		expires_at: '2099-01-01T00:00:00Z',
		created_at: '2026-02-01T00:00:00Z'
	}
];

let API_KEYS = buildApiKeys();
let APPLICATIONS = buildApplications();
let PRIORITIES = buildPriorities();
let DEVELOPERS = buildDevelopers();
let INVITATIONS = buildInvitations();

export const resetSettings = () => {
	PROVIDER_SETTINGS = buildProviderSettings();
	LIVE_SYNC_CALLS = 0;
	API_KEYS = buildApiKeys();
	APPLICATIONS = buildApplications();
	PRIORITIES = buildPriorities();
	DEVELOPERS = buildDevelopers();
	INVITATIONS = buildInvitations();
};

export const listApiKeys = () => API_KEYS;

export const createApiKey = (name: string) => {
	const created = {
		id: `key_${API_KEYS.length + 1}`,
		name,
		key_prefix: 'ow_live_new1',
		created_at: new Date().toISOString()
	};
	API_KEYS = [...API_KEYS, created];
	// The secret exists in exactly one response, which is the whole point of it.
	return { ...created, key: 'ow_live_new1_full_secret_value' };
};

export const renameApiKey = (id: string, name: string) => {
	const found = API_KEYS.find((key) => key.id === id);
	if (found) found.name = name;
	return found ?? null;
};

export const rotateApiKey = (id: string) => {
	const found = API_KEYS.find((key) => key.id === id);
	if (!found) return null;
	found.key_prefix = 'ow_live_rot8';
	return { ...found, key: 'ow_live_rot8_full_secret_value' };
};

export const deleteApiKey = (id: string) => {
	const before = API_KEYS.length;
	API_KEYS = API_KEYS.filter((key) => key.id !== id);
	return API_KEYS.length < before;
};

export const listApplications = () => APPLICATIONS;

export const createApplication = (name: string) => {
	const created = {
		id: `app_row_${APPLICATIONS.length + 1}`,
		app_id: `app_${APPLICATIONS.length + 1}0000000000000`,
		name,
		created_at: new Date().toISOString()
	};
	APPLICATIONS = [...APPLICATIONS, created];
	return { ...created, app_secret: 'app_secret_shown_once' };
};

export const rotateApplicationSecret = (appId: string) => {
	const found = APPLICATIONS.find((app) => app.app_id === appId);
	return found ? { ...found, app_secret: 'app_secret_rotated_once' } : null;
};

export const deleteApplication = (appId: string) => {
	const before = APPLICATIONS.length;
	APPLICATIONS = APPLICATIONS.filter((app) => app.app_id !== appId);
	return APPLICATIONS.length < before;
};

export const listProviderPriorities = () => ({ items: PRIORITIES.providers });
export const listDeviceTypePriorities = () => ({ items: PRIORITIES.deviceTypes });

export const saveProviderPriorities = (priorities: { provider: string; priority: number }[]) => {
	PRIORITIES.providers = [...priorities].sort((a, b) => a.priority - b.priority);
	return { items: PRIORITIES.providers };
};

export const saveDeviceTypePriorities = (
	priorities: { device_type: string; priority: number }[]
) => {
	PRIORITIES.deviceTypes = [...priorities].sort((a, b) => a.priority - b.priority);
	return { items: PRIORITIES.deviceTypes };
};

export const listDevelopers = () => DEVELOPERS;

export const deleteDeveloper = (id: string) => {
	const before = DEVELOPERS.length;
	DEVELOPERS = DEVELOPERS.filter((developer) => developer.id !== id);
	return DEVELOPERS.length < before;
};

export const listInvitations = () => INVITATIONS;

export const createInvitation = (email: string) => {
	const created = {
		id: `inv_${INVITATIONS.length + 1}`,
		email,
		token: `tok-${INVITATIONS.length + 1}`,
		status: 'sent',
		expires_at: '2099-01-01T00:00:00Z',
		created_at: new Date().toISOString()
	};
	INVITATIONS = [...INVITATIONS, created];
	return created;
};

export const revokeInvitation = (id: string) => {
	const before = INVITATIONS.length;
	INVITATIONS = INVITATIONS.filter((invitation) => invitation.id !== id);
	return INVITATIONS.length < before;
};

// --------------------------------------------------------------- lifecycle --

const MB = 1024 ** 2;

/** Proportions like a real install: the live series is nearly all of it. */
const buildLifecycle = () => ({
	settings: {
		rollup_enabled: true,
		history_rollup_enabled: false,
		delete_after_days: null as number | null
	},
	history_rollup: { state: 'off' },
	storage: {
		live_data_bytes: 38 * MB,
		live_index_bytes: 420 * MB,
		aggregate_data_bytes: 8 * 1024,
		aggregate_index_bytes: 48 * 1024,
		other_tables_bytes: 17 * MB,
		total_bytes: 475 * MB,
		live_row_count: 1946,
		aggregate_row_count: 0,
		live_data_span_days: 324
	}
});

let LIFECYCLE = buildLifecycle();
/** Every GET and PUT is a scan of the series table on the real backend. */
let LIFECYCLE_SCANS = 0;

export const resetLifecycle = () => {
	LIFECYCLE = buildLifecycle();
	LIFECYCLE_SCANS = 0;
};

export const lifecycleScans = () => LIFECYCLE_SCANS;

export const readLifecycle = () => {
	LIFECYCLE_SCANS += 1;
	return LIFECYCLE;
};

export const saveLifecycle = (body: {
	rollup_enabled: boolean;
	history_rollup_enabled: boolean;
	delete_after_days: number | null;
}) => {
	LIFECYCLE_SCANS += 1;
	LIFECYCLE = { ...LIFECYCLE, settings: { ...body } };
	return LIFECYCLE;
};

// -------------------------------------------------------------------- seed --

/** Copied from a real backend, so the page is tested against the true shapes. */
export const SEED_PRESETS = [
	{
		id: 'minimal',
		label: 'Minimal (Quick)',
		description: 'Small dataset for quick testing - 5 workouts, 5 sleeps, no time series.',
		profile: {
			preset: 'minimal',
			generate_workouts: true,
			generate_sleep: true,
			generate_time_series: false,
			generate_meals: false,
			providers: null,
			num_connections: 2,
			workout_config: {
				count: 5,
				workout_types: null,
				duration_min_minutes: 15,
				duration_max_minutes: 180,
				hr_min_range: [90, 120],
				hr_max_range: [140, 180],
				steps_range: [500, 20000],
				date_range_months: 6,
				date_from: null,
				date_to: null
			},
			sleep_config: {
				count: 5,
				duration_min_minutes: 300,
				duration_max_minutes: 600,
				nap_chance_pct: 10,
				weekend_catchup: false,
				date_range_months: 6,
				date_from: null,
				date_to: null,
				stage_profile: null,
				stage_distribution: {
					deep_pct_range: [15, 25],
					rem_pct_range: [20, 25],
					awake_pct_range: [2, 8]
				}
			},
			time_series_config: {
				enabled_types: [],
				include_blood_pressure: false,
				date_range_months: 6,
				date_from: null,
				date_to: null
			},
			meal_config: {
				meal_count: 50,
				calories_range: [150, 900],
				date_range_months: 6,
				date_from: null,
				date_to: null
			}
		}
	},
	{
		id: 'active_athlete',
		label: 'Active Athlete',
		description: 'High-volume training across running, cycling, swimming, and strength.',
		profile: {
			preset: 'active_athlete',
			generate_workouts: true,
			generate_sleep: true,
			generate_time_series: true,
			generate_meals: false,
			providers: null,
			num_connections: 2,
			workout_config: {
				count: 120,
				workout_types: ['running', 'cycling', 'swimming', 'strength_training'],
				duration_min_minutes: 30,
				duration_max_minutes: 180,
				hr_min_range: [80, 110],
				hr_max_range: [160, 195],
				steps_range: [2000, 25000],
				date_range_months: 6,
				date_from: null,
				date_to: null
			},
			sleep_config: {
				count: 30,
				duration_min_minutes: 300,
				duration_max_minutes: 600,
				nap_chance_pct: 10,
				weekend_catchup: false,
				date_range_months: 6,
				date_from: null,
				date_to: null,
				stage_profile: 'athlete_recovery',
				stage_distribution: {
					deep_pct_range: [15, 25],
					rem_pct_range: [20, 25],
					awake_pct_range: [2, 8]
				}
			},
			time_series_config: {
				enabled_types: [
					'heart_rate',
					'steps',
					'active_energy',
					'basal_energy',
					'distance_walking_running',
					'flights_climbed',
					'resting_heart_rate',
					'heart_rate_variability_sdnn',
					'oxygen_saturation',
					'skin_temperature',
					'respiratory_rate',
					'weight',
					'body_fat_percentage',
					'vo2_max',
					'running_power',
					'running_speed',
					'cadence',
					'power',
					'swimming_stroke_count'
				],
				include_blood_pressure: false,
				date_range_months: 6,
				date_from: null,
				date_to: null
			},
			meal_config: {
				meal_count: 50,
				calories_range: [150, 900],
				date_range_months: 6,
				date_from: null,
				date_to: null
			}
		}
	},
	{
		id: 'sleep_only',
		label: 'Sleep Only',
		description: 'Sleep records only - no workout data.',
		profile: {
			preset: 'sleep_only',
			generate_workouts: false,
			generate_sleep: true,
			generate_time_series: false,
			generate_meals: false,
			providers: null,
			num_connections: 2,
			workout_config: {
				count: 80,
				workout_types: null,
				duration_min_minutes: 15,
				duration_max_minutes: 180,
				hr_min_range: [90, 120],
				hr_max_range: [140, 180],
				steps_range: [500, 20000],
				date_range_months: 6,
				date_from: null,
				date_to: null
			},
			sleep_config: {
				count: 40,
				duration_min_minutes: 300,
				duration_max_minutes: 600,
				nap_chance_pct: 10,
				weekend_catchup: false,
				date_range_months: 6,
				date_from: null,
				date_to: null,
				stage_profile: 'optimal',
				stage_distribution: {
					deep_pct_range: [15, 25],
					rem_pct_range: [20, 25],
					awake_pct_range: [2, 8]
				}
			},
			time_series_config: {
				enabled_types: [],
				include_blood_pressure: false,
				date_range_months: 6,
				date_from: null,
				date_to: null
			},
			meal_config: {
				meal_count: 50,
				calories_range: [150, 900],
				date_range_months: 6,
				date_from: null,
				date_to: null
			}
		}
	}
];

export const SLEEP_PROFILES = [
	{
		id: 'optimal',
		label: 'Optimal Sleeper',
		description: 'Balanced stages - good sleep scores',
		distribution: {
			deep_pct_range: [18, 25],
			rem_pct_range: [20, 25],
			awake_pct_range: [2, 5]
		}
	},
	{
		id: 'deep_deficit',
		label: 'Deep Sleep Deficit',
		description: 'Low deep sleep - poor physical recovery',
		distribution: {
			deep_pct_range: [5, 10],
			rem_pct_range: [20, 25],
			awake_pct_range: [5, 10]
		}
	},
	{
		id: 'rem_deprived',
		label: 'REM Deprived',
		description: 'Low REM sleep - poor cognitive recovery',
		distribution: {
			deep_pct_range: [15, 22],
			rem_pct_range: [8, 13],
			awake_pct_range: [5, 10]
		}
	},
	{
		id: 'restless',
		label: 'Restless Sleeper',
		description: 'Excessive wake time - fragmented sleep',
		distribution: {
			deep_pct_range: [10, 15],
			rem_pct_range: [15, 20],
			awake_pct_range: [15, 25]
		}
	},
	{
		id: 'athlete_recovery',
		label: 'Athlete Recovery',
		description: 'Heavy deep sleep - optimal physical recovery',
		distribution: {
			deep_pct_range: [25, 35],
			rem_pct_range: [20, 25],
			awake_pct_range: [2, 5]
		}
	}
];

/** What the page last asked the generator for, so a test can read it back. */
let LAST_SEED: unknown = null;

export const resetSeed = () => {
	LAST_SEED = null;
};

export const lastSeed = () => LAST_SEED;

export const queueSeed = (body: { random_seed: number | null }) => {
	LAST_SEED = body;
	return { task_id: 'seed-task-1', status: 'dispatched', seed_used: body.random_seed ?? 424242 };
};

// ------------------------------------------------------------------- syncs --

const SYNC_USERS = [
	'00000000-0000-4000-8000-000000000007',
	'00000000-0000-4000-8000-000000000008',
	'00000000-0000-4000-8000-000000000009'
];

/**
 * Forty-five runs over three users, newest first, shaped like the real buffer:
 * mostly quiet pulls, one sync running, a few failures, and one backfill that
 * also has a stored record in Postgres.
 */
const buildGlobalRuns = () =>
	Array.from({ length: 45 }, (_, index) => {
		const at = new Date(Date.parse('2026-09-23T18:00:00Z') - index * 4 * 60_000);
		const status =
			index === 0
				? 'in_progress'
				: index % 11 === 5
					? 'failed'
					: index % 13 === 7
						? 'partial'
						: index % 3 === 0
							? 'success'
							: 'skipped';
		const provider = ['oura', 'suunto', 'garmin', 'whoop'][index % 4];
		return {
			run_id: index === 3 ? 'run_backfill_1' : `run_${index}`,
			user_id: SYNC_USERS[index % 3],
			provider,
			source: index === 3 ? 'backfill' : index % 5 === 0 ? 'webhook' : 'pull',
			stage: status === 'in_progress' ? 'processing' : 'completed',
			status,
			message:
				status === 'skipped'
					? `Sync from ${provider} completed, nothing new`
					: `Sync from ${provider} ${status === 'failed' ? 'failed' : 'completed'}`,
			progress: status === 'in_progress' ? 0.4 : 1,
			items_processed: status === 'in_progress' ? 40 : 12,
			items_total: status === 'in_progress' ? 100 : 12,
			error: status === 'failed' ? `${provider} API answered 503` : null,
			started_at: new Date(at.getTime() - 60_000).toISOString(),
			ended_at: status === 'in_progress' ? null : at.toISOString(),
			last_update: at.toISOString()
		};
	});

let GLOBAL_RUNS = buildGlobalRuns();
/** Every call scans the whole buffer on the real backend, so tests count them. */
let SYNC_SCANS = 0;

export const resetSyncs = () => {
	GLOBAL_RUNS = buildGlobalRuns();
	SYNC_SCANS = 0;
};

export const syncScans = () => SYNC_SCANS;

export const listGlobalRuns = (query: URLSearchParams) => {
	SYNC_SCANS += 1;
	const keep = (key: string, field: 'user_id' | 'provider' | 'status' | 'source') => {
		const wanted = query.get(key);
		return (run: (typeof GLOBAL_RUNS)[number]) => !wanted || run[field] === wanted;
	};
	return GLOBAL_RUNS.filter(keep('user_id', 'user_id'))
		.filter(keep('provider', 'provider'))
		.filter(keep('status', 'status'))
		.filter(keep('source', 'source'))
		.slice(0, Number(query.get('limit') ?? 50));
};

/** Only the backfill is in Postgres; live runs are not stored. */
export const storedRun = (runKey: string) =>
	runKey !== 'run_backfill_1'
		? null
		: {
				run_key: 'run_backfill_1',
				user_id: SYNC_USERS[0],
				provider: 'whoop',
				source: 'backfill',
				scope: 'historical',
				status: 'partial',
				trace_id: null,
				window_start: '2026-06-23T00:00:00Z',
				window_end: '2026-09-23T00:00:00Z',
				started_at: '2026-09-23T17:45:00Z',
				ended_at: '2026-09-23T17:48:30Z',
				items_inserted: 5120,
				items_updated: 7,
				error: null,
				data_types: [
					{
						data_type: 'sleep',
						kind: 'event',
						status: 'success',
						native_type: null,
						reported_records: 90,
						items_inserted: 90,
						items_updated: 0,
						covered_start: '2026-06-23T00:00:00Z',
						covered_end: '2026-09-23T00:00:00Z',
						error_code: null,
						error: null,
						attempt: 1
					},
					{
						data_type: 'workouts',
						kind: 'event',
						status: 'failed',
						native_type: null,
						reported_records: null,
						items_inserted: 0,
						items_updated: 0,
						covered_start: null,
						covered_end: null,
						error_code: 'rate_limited',
						error: 'Provider rate limit reached',
						attempt: 2
					}
				]
			};

/** The backend's cursor paging over records already filtered and ordered newest first. */
const cursorPage = <T extends { id: string }>(matching: T[], query: URLSearchParams) => {
	const limit = Number(query.get('limit') ?? 50);
	const cursor = query.get('cursor');
	const { id, backwards } = cursor ? decodeCursor(cursor) : { id: '', backwards: false };
	const found = cursor ? matching.findIndex((item) => item.id === id) : -1;

	const offset = backwards ? Math.max(found - limit, 0) : found + 1;
	const hasMore = backwards ? found > limit : offset + limit < matching.length;
	const data = matching.slice(offset, offset + limit);
	const previous = cursor && data.length && (!backwards || hasMore);

	return {
		data,
		pagination: {
			next_cursor: hasMore && data.length ? encodeCursor(data[data.length - 1].id, 'next') : null,
			previous_cursor: previous ? encodeCursor(data[0].id, 'prev') : null,
			has_more: hasMore,
			total_count: matching.length
		}
	};
};

const MEAL_SHAPES = [
	{
		type: 'breakfast',
		name: 'Oatmeal with banana',
		hour: '06:30',
		kcal: 420,
		protein: 14,
		carbs: 68,
		fat: 9
	},
	{
		type: 'lunch',
		name: 'Chicken salad',
		hour: '11:00',
		kcal: 610,
		protein: 42,
		carbs: 30,
		fat: 31
	},
	{ type: 'snack', name: null, hour: '14:30', kcal: 210, protein: 20, carbs: 22, fat: 7 }
];

const buildMeals = () =>
	Array.from({ length: 21 }, (_, index) => {
		const shape = MEAL_SHAPES[index % MEAL_SHAPES.length];
		const day = Math.floor(index / MEAL_SHAPES.length);
		return {
			id: `f0000000-0000-4000-8000-${String(index).padStart(12, '0')}`,
			timestamp: `${isoDay(day)}T${shape.hour}:00Z`,
			meal_type: shape.type,
			name: shape.name,
			source: {
				provider: 'apple',
				source: 'MyFitnessPal',
				device: null,
				device_type: null,
				device_name: null
			},
			calories_kcal: shape.kcal,
			macros: {
				protein_g: shape.protein,
				carbohydrates_g: shape.carbs,
				fat_g: shape.fat,
				fiber_g: 4
			},
			water_ml: null,
			nutrients: {
				dietary_energy_consumed: { value: shape.kcal, unit: 'kcal' },
				dietary_protein: { value: shape.protein, unit: 'g' },
				dietary_carbohydrates: { value: shape.carbs, unit: 'g' },
				dietary_fat_total: { value: shape.fat, unit: 'g' },
				dietary_fiber: { value: 4, unit: 'g' },
				dietary_sodium: { value: 380, unit: 'mg' },
				dietary_vitamin_c: { value: 12.5, unit: 'mg' }
			}
		};
	}).sort((a, b) => b.timestamp.localeCompare(a.timestamp));

let MEALS = buildMeals();

export const resetMeals = () => {
	MEALS = buildMeals();
};

export const deleteMeal = (id: string) => {
	const index = MEALS.findIndex((meal) => meal.id === id);
	if (index === -1) return false;
	MEALS.splice(index, 1);
	return true;
};

export const makeMeals = (query: URLSearchParams) => {
	const provider = query.get('provider') ?? '';
	const start = new Date(query.get('start_date') ?? 0).getTime();
	const end = new Date(query.get('end_date') ?? 0).getTime();

	const matching = MEALS.filter((meal) => {
		const at = new Date(meal.timestamp).getTime();
		return at >= start && at < end && (!provider || meal.source.provider === provider);
	});
	return cursorPage(matching, query);
};
