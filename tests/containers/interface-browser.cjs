const { chromium } = require('@playwright/test');
(async () => {
  const browser = await chromium.launch({headless:true});
  try {
    const page=await browser.newPage();
    await page.goto(process.env.INTERFACE_TEST_URL);
    await page.locator('input[type="password"]').waitFor({timeout:60000});
    if(await page.locator('input[type="text"]').count()<1) throw Error('Username input missing');
    console.log(JSON.stringify({check:'actual-streamlit-browser-password-login-rendered',ok:true}));
  } finally { await browser.close(); }
})().catch(error=>{console.error(error);process.exitCode=1;});
