import { apiGet } from './api';
import { optional } from './optional';
import type { Features } from '#lib/config/features.ts';

/** Mirrors `ConfigResponse`. A backend older than a flag leaves it out. */
export type AppConfig = {
	outgoing_webhooks_enabled: boolean;
	data_lifecycle_enabled?: boolean;
	email_enabled?: boolean;
	mobile_app_enabled?: boolean;
};

export const fetchFeatures = async (accessToken: string): Promise<Features> => {
	const config = await apiGet<AppConfig>('/api/v1/config', accessToken);
	return {
		lifecycle: config.data_lifecycle_enabled !== false,
		email: config.email_enabled !== false,
		// Off by default: without it the webhook endpoints answer 503.
		webhooks: config.outgoing_webhooks_enabled === true,
		// Off by default (MOBILE_APP_ENABLED): the Mobile app tab stays hidden until an instance asks for it.
		mobileApp: config.mobile_app_enabled === true
	};
};

/**
 * Unreadable config switches nothing off: each page then reports what is wrong itself.
 * The Mobile app tab is the exception: it is opt-in, so it stays hidden.
 */
export const readFeatures = (accessToken: string) =>
	optional(fetchFeatures(accessToken), {
		lifecycle: true,
		email: true,
		webhooks: true,
		mobileApp: false
	});
