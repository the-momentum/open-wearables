import { readFeatures } from '#lib/server/config.ts';
import { requireToken } from '#lib/server/guard.ts';
import type { LayoutServerLoad } from './$types';

export const load: LayoutServerLoad = async ({ locals }) => ({
	features: await readFeatures(await requireToken(locals))
});
