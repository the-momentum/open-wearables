import { requireToken } from '#lib/server/guard.ts';
import { fetchStoredRun } from '#lib/server/syncs.ts';
import type { RequestHandler } from './$types';

/** Fetched when a row opens, not for the whole list. */
export const GET: RequestHandler = async ({ params, locals }) => {
	const accessToken = await requireToken(locals);
	return Response.json({ stored: await fetchStoredRun(params.run, accessToken) });
};
