import type { Handle } from '@sveltejs/kit/hooks';
import { createAuthContext } from '#lib/server/auth.ts';
import { parseTheme, THEME_COOKIE, themeClass } from '#lib/theme.ts';

export const handle: Handle = async ({ event, resolve }) => {
	event.locals.auth = createAuthContext(event.cookies);
	event.locals.theme = parseTheme(event.cookies.get(THEME_COOKIE));

	// Rendered into <html> so a chosen theme is there before the first paint.
	return resolve(event, {
		transformPageChunk: ({ html }) => html.replace('%ow.theme%', themeClass(event.locals.theme))
	});
};
