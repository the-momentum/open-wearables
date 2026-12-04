import { error } from '@sveltejs/kit';
import { attempt, field } from '$lib/server/form';
import { requireToken } from '$lib/server/guard';
import {
	fetchAppEntitlement,
	fetchAppRegistration,
	registerApp,
	unregisterApp,
	type AppEntitlement
} from '$lib/server/app-registration';
import { readFeatures } from '$lib/server/config';
import { fetchInstanceSettings, saveInstanceSettings } from '$lib/server/instance';
import type { Actions, PageServerLoad } from './$types';

/** The tab is opt-in (MOBILE_APP_ENABLED): switched off, it is not there at all. */
async function requireMobileApp(locals: App.Locals) {
	const accessToken = await requireToken(locals);
	if (!(await readFeatures(accessToken)).mobileApp) error(404, 'Not found');
	return accessToken;
}

export const load: PageServerLoad = async ({ locals, parent }) => {
	const { developer, features } = await parent();
	if (!features.mobileApp) error(404, 'Not found');
	const accessToken = await requireToken(locals);
	const [registration, settings] = await Promise.all([
		fetchAppRegistration(accessToken),
		fetchInstanceSettings(accessToken)
	]);
	let entitlement: AppEntitlement | null = null;
	if (registration.status === 'active') {
		// The license server being down must not take the tab with it.
		entitlement = await fetchAppEntitlement(accessToken).catch(() => null);
	}
	return { registration, entitlement, settings, developerEmail: developer?.email ?? '' };
};

export const actions: Actions = {
	register: async ({ request, locals }) => {
		const accessToken = await requireMobileApp(locals);
		const form = await request.formData();
		const input = {
			admin_email: field(form, 'admin_email'),
			accept_terms: form.get('accept_terms') === 'on',
			marketing_consent: form.get('marketing_consent') === 'on'
		};
		return attempt('register', input, () => registerApp(input, accessToken));
	},

	unregister: async ({ locals }) => {
		const accessToken = await requireMobileApp(locals);
		return attempt('unregister', {}, () => unregisterApp(accessToken));
	},

	save: async ({ request, locals }) => {
		const accessToken = await requireMobileApp(locals);
		const form = await request.formData();
		const update = {
			organization_name: field(form, 'organization_name') || null,
			logo_url: field(form, 'logo_url') || null,
			support_email: field(form, 'support_email') || null
		};
		return attempt(
			'save',
			update,
			() => saveInstanceSettings(update, accessToken),
			() => ({ saved: true })
		);
	},

	saveLegal: async ({ request, locals }) => {
		const accessToken = await requireMobileApp(locals);
		const form = await request.formData();
		const update = {
			privacy_policy_url: field(form, 'privacy_policy_url') || null,
			terms_url: field(form, 'terms_url') || null,
			require_acceptance: field(form, 'require_acceptance') === 'true'
		};
		return attempt(
			'saveLegal',
			update,
			() => saveInstanceSettings(update, accessToken),
			() => ({ saved: true })
		);
	},

	publishLegal: async ({ locals }) => {
		const accessToken = await requireMobileApp(locals);
		return attempt(
			'publishLegal',
			{},
			() => saveInstanceSettings({ bump_legal_documents_version: true }, accessToken),
			() => ({ saved: true })
		);
	}
};
