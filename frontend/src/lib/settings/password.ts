/** The backend's default `MIN_PASSWORD_LENGTH`, for when it cannot be asked. */
export const DEFAULT_MIN_PASSWORD_LENGTH = 8;

/** Checked before the API: it never sees the confirmation, and words the length rule as pydantic does. */
export function newPasswordProblem(
	password: string,
	confirmation: string,
	minLength = DEFAULT_MIN_PASSWORD_LENGTH
): string | null {
	if (password.length < minLength) {
		return `The password must be at least ${minLength} characters.`;
	}
	if (password !== confirmation) return 'The confirmation does not match the password.';
	return null;
}
