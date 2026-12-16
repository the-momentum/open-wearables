import { json } from '@sveltejs/kit';
import { fetchWorkoutTotals } from '#lib/server/workouts.ts';
import { requireToken } from '#lib/server/guard.ts';
import { parsePeriod } from '#lib/filters/period.ts';
import { toWorkoutTotals } from '#lib/workouts/totals.ts';
import type { RequestHandler } from './$types';

export const GET: RequestHandler = async ({ params, url, locals }) => {
	const accessToken = await requireToken(locals);
	const totals = await fetchWorkoutTotals(params.id, accessToken, {
		period: parsePeriod(url.searchParams),
		provider: url.searchParams.get('provider') ?? '',
		type: url.searchParams.get('type') ?? '',
		topSourceOnly: url.searchParams.get('top') === '1'
	});
	return json(toWorkoutTotals(totals));
};
