import { apiGet } from './api';
import { optional } from './optional';
import { DEFAULT_MIN_PASSWORD_LENGTH } from '$lib/settings/password';

/** Mirrors `PasswordPolicy`; public, since the invitation page has no session yet. */
type PasswordPolicy = { min_length: number };

/** The backend's `MIN_PASSWORD_LENGTH`; a backend too old to say keeps the default. */
export const readMinPasswordLength = () =>
	optional(
		apiGet<PasswordPolicy>('/api/v1/auth/password-policy').then((policy) => policy.min_length),
		DEFAULT_MIN_PASSWORD_LENGTH
	);
