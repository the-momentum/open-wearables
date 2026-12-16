import { fail, redirect } from '@sveltejs/kit';
import { resolve } from '$app/paths';
import {
	API,
	ApiError,
	apiGet,
	login,
	type Developer,
	type TokenResponse
} from '#lib/server/api.ts';
import { createSession } from '#lib/server/session.ts';
import type { Actions, PageServerLoad } from './$types';

export const load: PageServerLoad = async ({ locals }) => {
	if (locals.auth.session()) redirect(303, resolve('dashboard'));
};

export const actions: Actions = {
	default: async ({ request, cookies }) => {
		const form = await request.formData();
		const email = String(form.get('email') ?? '').trim();
		const password = String(form.get('password') ?? '');

		if (!email || !password) {
			return fail(400, { email, message: 'Enter your email and password.' });
		}

		let tokens: TokenResponse;
		try {
			tokens = await login(email, password);
			const developer = await apiGet<Developer>(API.me, tokens.access_token);
			createSession(cookies, tokens, developer);
		} catch (error) {
			// One message for both: naming the wrong field reveals which accounts exist.
			if (error instanceof ApiError && error.status === 401) {
				return fail(401, { email, message: 'Incorrect email or password.' });
			}
			// The default admin password is refused in production; the API says how to replace it.
			if (error instanceof ApiError && error.status === 403) {
				return fail(403, { email, message: error.message });
			}
			if (error instanceof ApiError && error.status === 429) {
				return fail(429, { email, message: error.message });
			}
			return fail(503, { email, message: 'Could not reach the server. Try again.' });
		}

		// Outside the try: redirect() throws, and would be caught above.
		redirect(303, resolve(tokens.password_change ? '/change-password' : '/dashboard'));
	}
};
