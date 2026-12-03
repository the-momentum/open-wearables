import { describe, expect, it } from 'vitest';
import { newPasswordProblem } from './password';

describe('newPasswordProblem', () => {
	it('holds the default minimum of 8', () => {
		expect(newPasswordProblem('1234567', '1234567')).toBe(
			'The password must be at least 8 characters.'
		);
		expect(newPasswordProblem('12345678', '12345678')).toBeNull();
	});

	it("follows the backend's minimum", () => {
		expect(newPasswordProblem('12345678', '12345678', 12)).toBe(
			'The password must be at least 12 characters.'
		);
		expect(newPasswordProblem('123456789012', '123456789012', 12)).toBeNull();
	});

	it('refuses a confirmation that does not match', () => {
		expect(newPasswordProblem('12345678', '12345679')).toBe(
			'The confirmation does not match the password.'
		);
	});
});
