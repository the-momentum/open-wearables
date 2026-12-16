import { defineEnvVars } from '@sveltejs/kit/env';

/**
 * Every variable the portal reads, resolved when the server starts, so one image
 * fits any backend. None of them is validated: a missing one has a fallback, and
 * a stricter schema would stop deployments that run today.
 */
export const variables = defineEnvVars({
	// Customers set this name in their own deployments, so it must not change.
	VITE_API_URL: {
		public: true,
		schema: (value) => value,
		description: 'Public URL of the API, as a browser or phone reaches it.'
	},
	API_URL: {
		schema: (value) => value,
		description: "Optional shortcut for the portal server's own hop to the API."
	},
	OW_E2E: {
		schema: (value) => value,
		description: 'Set to 1 by the e2e suite only; opens `/__e2e/reset`.'
	}
});
