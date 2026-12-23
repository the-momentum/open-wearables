import { fetchBody } from '#lib/server/body.ts';
import { requireToken } from '#lib/server/guard.ts';
import { fetchProviders } from '#lib/server/providers.ts';
import { defaultRange, parsePeriod, periodWindow } from '#lib/filters/period.ts';
import { userActions } from '#lib/server/user-actions.ts';
import type { Actions, PageServerLoad } from './$types';

/**
 * A snapshot, not a list: `/summaries/body` answers with one object and no
 * pagination. The period drives the trends underneath it, which come from the
 * time series instead.
 */
export const load: PageServerLoad = async ({ params, url, locals }) => {
	const accessToken = await requireToken(locals);

	// The trends need bounds, and "all time" would ask for a decade of readings
	// to draw a line nobody can read. A window is the honest default here.
	const asked = parsePeriod(url.searchParams, defaultRange());
	const period = asked.from ? asked : defaultRange();

	const [providers, body] = await Promise.all([
		fetchProviders(accessToken),
		fetchBody(params.id, accessToken)
	]);

	return { period, window: periodWindow(period), body, providers };
};

/** The header sits in the layout, so its actions have to exist on every tab. */
export const actions = userActions as Actions;
