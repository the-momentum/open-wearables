import { VITE_API_URL } from '$app/env/public';

/** What a client dials, unlike the server's own API_URL. Empty when unset. */
export const publicApiUrl = (): string => VITE_API_URL ?? '';
