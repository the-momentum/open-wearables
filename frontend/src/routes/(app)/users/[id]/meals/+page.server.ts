import { attempt } from '#lib/server/form.ts';
import { userActions } from '#lib/server/user-actions.ts';
import { fetchConnections } from '#lib/server/connections.ts';
import { requireToken } from '#lib/server/guard.ts';
import { knownProvider } from '#lib/server/events.ts';
import { deleteMeal, fetchMeals } from '#lib/server/meals.ts';
import { fetchProviders } from '#lib/server/providers.ts';
import { parsePeriod } from '#lib/filters/period.ts';
import { isPageSize } from '#lib/lists/pagination.ts';
import type { Actions, PageServerLoad } from './$types';

export const load: PageServerLoad = async ({ params, url, locals }) => {
	const accessToken = await requireToken(locals);
	const period = parsePeriod(url.searchParams);

	const askedProvider = url.searchParams.get('provider') ?? '';
	const cursor = url.searchParams.get('cursor') ?? '';

	const asked = Number(url.searchParams.get('size'));
	const pageSize = isPageSize(asked) ? asked : 10;

	const options = Promise.all([
		fetchProviders(accessToken),
		fetchConnections(params.id, accessToken)
	]);

	const query = (provider: string) =>
		fetchMeals(params.id, accessToken, { period, provider, cursor, limit: pageSize });

	const started = askedProvider ? null : query('');

	const [providers, connections] = await options;
	const provider = knownProvider(connections, askedProvider);

	const meals = (await started) ?? (await query(provider));

	return { period, provider, meals, providers, connections, pageSize };
};

export const actions: Actions = {
	...userActions,

	deleteMeal: async ({ params, request, locals }) => {
		const accessToken = await requireToken(locals);
		const id = String((await request.formData()).get('meal') ?? '');

		return attempt('deleteMeal', { meal: id }, () => deleteMeal(params.id, id, accessToken));
	}
};
