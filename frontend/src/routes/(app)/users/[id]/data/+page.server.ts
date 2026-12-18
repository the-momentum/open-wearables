import { fetchConnections } from '#lib/server/connections.ts';
import { requireToken } from '#lib/server/guard.ts';
import { fetchProviders } from '#lib/server/providers.ts';
import { fetchDataSummary, fetchDataTimeline } from '#lib/server/summary.ts';
import { lastDays, parsePeriod } from '#lib/filters/period.ts';
import type { TimelineGroupBy } from '#lib/summary/types.ts';
import { userActions } from '#lib/server/user-actions.ts';
import type { Actions, PageServerLoad } from './$types';

/**
 * Both aggregates scan this user's slice of series_sample, which is why
 * Data Summary is its own route: opening a user to check an email must not pay
 * for them.
 */
export const load: PageServerLoad = async ({ params, url, locals }) => {
	const accessToken = await requireToken(locals);
	// Aggregates only, no paging, so the heaviest tab opens on a month rather than all time.
	const period = parsePeriod(url.searchParams, lastDays(30));

	const asked = url.searchParams.get('provider') ?? '';
	const timelines = (provider: string) => {
		const timeline = (groupBy: TimelineGroupBy) =>
			fetchDataTimeline(params.id, accessToken, period, groupBy, provider);
		return Promise.all([timeline('series_type'), timeline('provider'), timeline('workout_type')]);
	};

	// The scans start with the lookups, not after them: only a provider filter
	// has to wait for the connections, to be checked against them.
	const summaryStarted = fetchDataSummary(params.id, accessToken, period);
	const unfilteredStarted = asked ? null : timelines('');

	// Connections, not the period's own providers: a filter that vanishes as you
	// step through days is worse than no filter.
	const [providers, connections] = await Promise.all([
		fetchProviders(accessToken),
		fetchConnections(params.id, accessToken)
	]);

	// A provider this user has no connection to is a typo, not a filter. The API
	// takes a ProviderName enum, so passing one through would 422 the timelines.
	const provider = connections.some((connection) => connection.provider === asked) ? asked : '';

	const [summary, [byType, byProvider, byWorkout]] = await Promise.all([
		summaryStarted,
		unfilteredStarted ?? timelines(provider)
	]);

	return { period, provider, summary, byType, byProvider, byWorkout, providers, connections };
};

/** The header sits in the layout, so its actions have to exist on every tab. */
export const actions = userActions as Actions;
