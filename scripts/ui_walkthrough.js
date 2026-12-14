// UI smoke test + walkthrough screenshots. Requires: web app on :8000, fictional fixture site on :8765, demo DB.
// Run: node scripts/ui_walkthrough.js   (screenshots -> docs/screenshots)
const { chromium } = require('playwright');
const { execSync } = require('child_process');
const fs = require('fs');
const B = 'http://127.0.0.1:8000';
const PW = process.env.A2F_DEMO_PASSWORD || 'ami-demo-2026!';
const OUT = 'docs/screenshots';
fs.mkdirSync(OUT, { recursive: true });
const results = [];
function check(name, cond) { results.push(`${cond ? 'PASS' : 'FAIL'}  ${name}`); if (!cond) process.exitCode = 1; }
function worker() { execSync('. .venv/bin/activate && python -W ignore -m a2f.cli worker --once --tick 0', { shell: '/bin/bash', stdio: 'ignore' }); }

(async () => {
  const browser = await chromium.launch();
  async function as(role) {
    const ctx = await browser.newContext({ viewport: { width: 1360, height: 900 }, deviceScaleFactor: 2 });
    const page = await ctx.newPage();
    const errors = [];
    page.on('pageerror', e => errors.push(String(e)));
    page.on('console', m => { if (m.type() === 'error') errors.push(m.text()); });
    await page.goto(B + '/login');
    await page.fill('#email', `${role.replace('_', '-')}@demo.a2f.local`);
    await page.fill('#password', PW);
    await page.click('button[type=submit]');
    await page.waitForLoadState('networkidle');
    page._errors = errors;
    return page;
  }
  const shot = (page, name) => page.screenshot({ path: `${OUT}/${name}.png`, fullPage: true });

  // 1. Advisor: dashboard, explorer, product detail
  let p = await as('advisor');
  await p.goto(B + '/dashboard');
  await shot(p, '01_dashboard');
  check('dashboard renders KPIs', await p.locator('.kpi').count() >= 4);
  await p.goto(B + '/explore?country=KE&include_demo=1');
  await shot(p, '02_explorer');
  check('explorer lists Kenya products', (await p.textContent('#results')).includes('Ota Growth loan'));
  await p.selectOption('#instrument_class', 'grant');
  await p.waitForTimeout(800);
  check('htmx filter narrows to grants', !(await p.textContent('#results')).includes('Ota Growth loan'));
  await p.goto(B + '/products/PRD-000007');
  await shot(p, '03_product_unverified_heva');
  check('unverified product shows warning', (await p.textContent('main')).includes('Not verified'));
  check('legacy open label retained but not asserted', (await p.textContent('main')).includes("'Open now'"));

  // 2. Advisor: SME matching
  await p.goto(B + '/match');
  await p.fill('#label', 'KE-DEMO-001');
  await p.selectOption('#legal_form', 'limited_company');
  await p.fill('#years_operating', '4');
  await p.selectOption('#sector', 'general');
  await p.selectOption('#purpose', 'working_capital');
  await p.selectOption('#stage', 'growth');
  await p.fill('#funding_amount__amount', '2000000');
  await p.check('input[name=instruments_acceptable][value=debt]');
  await p.check('input[name=instruments_acceptable][value=grant]');
  await p.selectOption('#women_owned_or_led', 'yes');
  await p.selectOption('#matching_funds', 'yes');
  await p.selectOption('#credit_ok', 'yes');
  await p.selectOption('#collateral_available', 'no');
  for (const d of ['id_government', 'business_registration_cert', 'bank_statements_6m', 'budget_use_of_funds'])
    await p.check(`input[name=documents_held][value=${d}]`);
  await p.check('input[name=scope][value=include_unverified]');
  await p.check('input[name=consent]');
  await p.click('button.btn.brand');
  await p.waitForLoadState('networkidle');
  await shot(p, '04_match_results');
  const mtext = await p.textContent('main');
  check('match shows eligible & ready (DEMO growth loan)', mtext.includes('Eligible and ready to apply') && mtext.includes('DEMO SME Growth Loan'));
  check('match shows documents-missing outcome', mtext.includes('Eligible, documents missing'));
  check('match shows ineligible with collateral reason', mtext.includes('Collateral covering the loan is mandatory'));
  check('legacy records only pending verification', mtext.includes('Likely eligible, verification required'));
  check('disclaimer present', mtext.includes('not a prediction or promise'));
  check('advisor page had no JS errors', p._errors.length === 0);

  // 3. Analyst adds a source (fictional fixture site); admin approves
  p = await as('analyst');
  await p.goto(B + '/sources');
  await p.fill('input[name=name]', 'Fixture Fund (FICTIONAL TEST SITE) opportunities');
  await p.fill('input[name=url]', 'http://127.0.0.1:8765/fixture-fund/opportunities.html');
  await p.fill('input[name=country_tags]', 'KE');
  await p.selectOption('form[action="/sources"] select[name=institution_id]', { label: 'DEMO Fixture Fund (fictional crawler test site)' });
  await p.fill('input[name=min_interval_seconds]', '1');
  await p.click('form[action="/sources"] button');
  await p.waitForLoadState('networkidle');
  const srcUrl = p.url();
  const stext = (await p.textContent('main')).replace(/\s+/g, ' ');
  check('source created inactive and unapproved', /Active\s*False/.test(stext) && /Approved\s*—\s*by\s*—/.test(stext));
  const a = await as('admin');
  await a.goto(srcUrl);
  await a.fill('input[name=terms_note]', 'Fictional local fixture site; robots.txt allows /fixture-fund/');
  await a.click('form[action$="/approve"] button');
  await a.waitForLoadState('networkidle');
  await a.click('form[action$="/run"] button');
  worker();
  await a.goto(srcUrl);
  await shot(a, '05_source_run_log');
  check('crawl run succeeded', (await a.textContent('main')).includes('Succeeded'));

  // 4. Discovery inbox -> triage -> verify -> approve (three different people)
  await p.goto(B + '/discovery');
  await shot(p, '06_discovery_inbox');
  await p.click('text=Green SME Grant 2027');
  const candUrl = p.url();
  await p.click('form[action$="/triage"] button');
  await p.fill('form[action$="/request_verification"] input[name=note]', 'Check deadline and amount on the official page');
  await p.click('form[action$="/request_verification"] button');
  const r = await as('reviewer');
  await r.goto(candUrl);
  await r.fill('textarea[name=excerpt]', 'Deadline: 15 January 2027. KES 1,000,000 – KES 5,000,000. Applications are open. (fictional fixture page)');
  await r.click('form[action$="/verify"] button');
  await r.waitForLoadState('networkidle');
  const pub = await as('publisher');
  await pub.goto(candUrl);
  await pub.fill('form[action$="/approve"] input[name=rationale]', 'Verified by reviewer against the official page');
  await pub.click('form[action$="/approve"] button');
  await pub.waitForLoadState('networkidle');
  await shot(pub, '07_candidate_approved_history');
  check('candidate approved and applied', (await pub.textContent('main')).includes('Applied to CAL-'));

  // 5. Publisher changes the deadline on the "funder site"; crawler detects; diff awaits review
  fs.copyFileSync('var/demo_site/fixture-fund/opportunities_v2.html', 'var/demo_site/fixture-fund/opportunities.html');
  await a.goto(srcUrl);
  await a.click('form[action$="/run"] button');
  execSync(". .venv/bin/activate && psql -q postgresql://a2f_owner:devowner@127.0.0.1/a2f -c \"UPDATE domain_state SET next_allowed_at = now()\"", { shell: '/bin/bash' });
  worker();
  await r.goto(B + '/discovery');
  const changeLink = r.locator('tr', { hasText: 'closes_at' }).locator('a').first();
  await changeLink.click();
  await shot(r, '08_change_detected_diff');
  const ctext = await r.textContent('main');
  check('diff shows 2027-01-15 -> 2027-01-31', ctext.includes('2027-01-15') && ctext.includes('2027-01-31'));
  check('published record unchanged until approval', ctext.includes('stays unchanged until approval'));

  // 6. Governance screens
  await a.goto(B + '/admin?tab=imports&disposition=needs_review');
  await shot(a, '09_admin_reconciliation');
  check('reconciliation shows needs_review rows', (await a.textContent('main')).includes('URL conflict'));
  await a.goto(B + '/admin?tab=users');
  await shot(a, '10_admin_roles_matrix');
  await a.goto(B + '/dashboard');
  await shot(a, '11_dashboard_admin_after_flow');

  // 7. External viewer cannot see internal data
  const ext = await as('external_viewer');
  await ext.goto(B + '/discovery');
  check('external viewer blocked from discovery inbox', (await ext.textContent('main')).includes('403'));
  await ext.goto(B + '/explore?include_demo=1');
  await shot(ext, '12_external_viewer_explorer');
  check('external viewer sees no unpublished or demo products', (await ext.textContent('#results')).includes('0 products'));

  // 8. Mobile layout
  const mctx = await browser.newContext({ ...require('playwright').devices['iPhone 13'] });
  const m = await mctx.newPage();
  await m.goto(B + '/login');
  await m.fill('#email', 'advisor@demo.a2f.local'); await m.fill('#password', PW); await m.click('button[type=submit]');
  await m.goto(B + '/explore?country=KE');
  await m.screenshot({ path: `${OUT}/13_mobile_explorer.png`, fullPage: false });
  const overflow = await m.evaluate(() => document.documentElement.scrollWidth > window.innerWidth + 2);
  check('mobile: no horizontal page overflow', !overflow);

  await browser.close();
  fs.writeFileSync(`${OUT}/RESULTS.txt`, results.join('\n') + '\n');
  console.log(results.join('\n'));
})();
