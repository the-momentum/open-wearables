import { requireToken } from '#lib/server/guard.ts';
import { fetchSamples, NO_SAMPLES, samplesFor } from '#lib/server/timeseries.ts';
import { ACTIVITY_TYPES } from '#lib/timeseries/samples.ts';
import type { RequestHandler } from './$types';

export const GET: RequestHandler = async ({ params, url, locals }) => {
	const accessToken = await requireToken(locals);
	const asked = samplesFor(url, ACTIVITY_TYPES);
	if (!asked) return Response.json(NO_SAMPLES);

	return Response.json(await fetchSamples(params.id, accessToken, asked.window, asked.provider));
};
