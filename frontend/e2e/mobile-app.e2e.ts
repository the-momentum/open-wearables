import { expect, test } from '@playwright/test';
import { signIn } from './support';

test.beforeEach(async ({ page, request }) => {
	await request.post('http://localhost:8787/__reset');
	await signIn(page);
});

test('leaves the Mobile app tab out until the instance switches it on', async ({ page }) => {
	const tabs = page.getByRole('navigation', { name: 'Settings sections' });
	await page.goto('/settings');
	await expect(tabs.getByRole('link', { name: 'Providers' })).toBeVisible();
	await expect(tabs.getByRole('link', { name: 'Mobile app' })).toHaveCount(0);
	await expect(tabs.getByRole('link', { name: 'Organisation' })).toHaveCount(0);

	const response = await page.goto('/settings/mobile-app');
	expect(response?.status()).toBe(404);
});

test('keeps registration, organisation and legal documents on one tab', async ({
	page,
	request
}) => {
	await request.post('http://localhost:8787/__mobile-app-on');
	const tabs = page.getByRole('navigation', { name: 'Settings sections' });
	await page.goto('/settings');
	await tabs.getByRole('link', { name: 'Mobile app' }).click();

	await expect(page).toHaveURL('/settings/mobile-app');
	await expect(tabs.getByRole('link', { name: 'Organisation' })).toHaveCount(0);
	await expect(page.getByRole('button', { name: 'Register instance' })).toBeVisible();
	await expect(
		page.getByRole('checkbox', {
			name: 'I agree to the Open Wearables Terms of Service on behalf of myself or my organization.'
		})
	).toBeVisible();
	await expect(page.getByRole('link', { name: 'Open Wearables Terms of Service' })).toHaveAttribute(
		'href',
		'https://openwearables.io/terms'
	);
	await expect(page.getByRole('link', { name: 'Privacy Policy', exact: true })).toHaveAttribute(
		'href',
		'https://openwearables.io/instance-privacy-policy'
	);
	await expect(page.getByLabel('Organisation name')).toHaveValue('Acme Health');
	await expect(page.getByLabel('Privacy policy URL')).toBeVisible();

	await page.getByLabel('Organisation name').fill('Acme Wellness');
	await page.getByRole('button', { name: 'Save' }).first().click();
	await expect(page.getByRole('status').filter({ hasText: 'Saved' })).toBeVisible();
	await page.reload();
	await expect(page.getByLabel('Organisation name')).toHaveValue('Acme Wellness');

	expect((await page.goto('/settings/organisation'))?.status()).toBe(404);
});

test('picks the data types and history the app syncs', async ({ page, request }) => {
	await request.post('http://localhost:8787/__mobile-app-on');
	await page.goto('/settings/mobile-app');
	const card = page.locator('form[action="?/saveSync"]');
	const save = card.getByRole('button', { name: 'Save' });
	const types = card.getByRole('group', { name: 'Data types' });
	const history = card.getByRole('group', { name: 'History' });
	await expect(types.getByRole('button', { name: 'Everything the app supports' })).toHaveAttribute(
		'aria-pressed',
		'true'
	);
	await expect(history.getByRole('button', { name: 'All' })).toHaveAttribute(
		'aria-pressed',
		'true'
	);

	await types.getByRole('button', { name: 'Only these' }).click();
	await expect(card.getByText('6 of 6 types')).toBeVisible();
	for (let left = 3; left > 0; left--) {
		const clear = card.getByRole('button', { name: 'Clear all' });
		await expect(clear).toHaveCount(left);
		await clear.first().click();
	}
	await expect(save).toBeDisabled();
	await card.getByRole('button', { name: 'Nutrition' }).click();
	await card.getByRole('button', { name: 'Vitamin C' }).click();

	// An empty box must not be saved as "all history".
	await history.getByRole('button', { name: 'Custom' }).click();
	await expect(save).toBeDisabled();
	await card.getByLabel('Days back').fill('14');
	await save.click();
	await expect(card.getByRole('status')).toHaveText('Saved');

	await page.reload();
	await expect(card.getByText('1 of 6 types')).toBeVisible();
	await expect(card.getByLabel('Days back')).toHaveValue('14');
});

test('keeps unsaved edits while it waits for the registration to be confirmed', async ({
	page,
	request
}) => {
	await request.post('http://localhost:8787/__mobile-app-on');
	await request.post('http://localhost:8787/__registration-pending');
	await page.goto('/settings/mobile-app');
	await expect(page.getByRole('button', { name: 'Send the link again' })).toBeVisible();
	const card = page.locator('form[action="?/saveSync"]');

	await page.getByLabel('Organisation name').fill('Acme Wellness');
	await card.getByRole('button', { name: 'Only these' }).click();
	await card.getByRole('button', { name: 'Clear all' }).first().click();
	const picked = await card.getByText(/ of 6 types/).textContent();

	// Two, so the first one's data is on the page before the fields are read.
	for (let refresh = 0; refresh < 2; refresh++) {
		await page.waitForResponse((response) => response.url().includes('__data.json'));
	}

	await expect(page.getByLabel('Organisation name')).toHaveValue('Acme Wellness');
	expect(await card.getByText(/ of 6 types/).textContent()).toBe(picked);
	expect(picked).not.toContain('6 of 6');
});

test('loses only the Synced data card when the data types cannot be loaded', async ({
	page,
	request
}) => {
	await request.post('http://localhost:8787/__mobile-app-on');
	await request.post('http://localhost:8787/__fail/app-health-types');
	await page.goto('/settings/mobile-app');

	await expect(page.getByText('The data types could not be loaded.')).toBeVisible();
	await expect(page.locator('form[action="?/saveSync"]')).toHaveCount(0);
	await expect(page.getByRole('button', { name: 'Register instance' })).toBeVisible();
	await expect(page.getByLabel('Organisation name')).toHaveValue('Acme Health');
});
