import type { ReadonlyURL } from '$app/state';

/** Merge query changes into the current URL; a null value drops the key. */
export function withParams(url: URL | ReadonlyURL, changes: Record<string, string | null>): string {
	const next = new URL(url.href);
	for (const [key, value] of Object.entries(changes)) {
		if (value === null) next.searchParams.delete(key);
		else next.searchParams.set(key, value);
	}
	return `${next.pathname}${next.search}`;
}

/** The path itself or anything under it, so `/users/abc` is within `/users`. */
export const isWithin = (pathname: string, base: string) =>
	pathname === base || pathname.startsWith(`${base}/`);
