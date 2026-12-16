import { defineEnvVars } from '@sveltejs/kit/env';

// @migration-task Review dynamic environment variables. They accept missing values (`undefined`), add stricter validation where a value is required.
export const variables = defineEnvVars({
	OW_E2E: { schema: (input) => input },
	API_URL: { schema: (input) => input },
	VITE_API_URL: { public: true, schema: (input) => input }
});
