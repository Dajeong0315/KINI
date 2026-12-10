"""Chrome timings over an existing approved tunnel; no screenshots/private logs.

The SSH bootstrap authenticates the protected demo account and keeps its token
in memory only. Mutating fetches are rejected before transmission. HTTP caching
remains enabled (Playwright routing would disable it and invalidate this test).
"""
import argparse
import json
from pathlib import Path
import subprocess
import time


def benchmark(base, output):
    from playwright.sync_api import sync_playwright
    bootstrap = ("import runpy,json;v=runpy.run_path('/var/tmp/kini-service-latency-20261210.py');"
                 "s,a,h,t=v['authenticate']();print(json.dumps({'token':a['access_token']}))")
    result = subprocess.run(['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10',
        '-o', 'StrictHostKeyChecking=yes', 'kini-b', 'sudo /opt/kini-b/current/.venv/bin/python -'],
        input=bootstrap, text=True, capture_output=True, check=True)
    auth = json.loads(result.stdout)
    results = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            executable_path='C:/Program Files/Google/Chrome/Application/chrome.exe', headless=True)
        context = browser.new_context(viewport={'width':390, 'height':844})
        context.add_cookies([{'name':'kini_household_session', 'value':auth['token'],
            'url':base + '/api/auth', 'httpOnly':True, 'secure':base.startswith('https:'), 'sameSite':'Strict'}])
        context.add_init_script("""
          const originalFetch = globalThis.fetch;
          globalThis.fetch = function(input, options={}) {
            if (String(input).includes('/api/') && !['GET','HEAD'].includes(options.method || 'GET'))
              return Promise.reject(new TypeError('benchmark_readonly'));
            return originalFetch.call(this,input,options);
          };
          Object.defineProperty(globalThis,'KINIAPI',{configurable:true,set(value){
            Object.defineProperty(globalThis,'KINIAPI',{value,configurable:true});
            const original=value.createClient;value.createClient=function(...args){
              const client=original.apply(this,args);globalThis.__performanceClient=client;return client;
            };
          }});
        """)
        page = context.new_page()
        for turn in range(2):
            started = time.perf_counter()
            if turn == 0: page.goto(base + '/mobile#profile', wait_until='networkidle', timeout=60000)
            else: page.reload(wait_until='networkidle', timeout=60000)
            page.wait_for_function('globalThis.__performanceClient?.state.session && document.body.getAttribute("aria-busy")==="false"', timeout=45000)
            resources = page.evaluate("""performance.getEntriesByType('resource')
              .filter(r=>r.name.includes('/static/')).map(r=>({
                name:r.name.split('/static/')[1].split('?')[0],duration_ms:Math.round(r.duration),
                bytes:r.encodedBodySize,transfer:r.transferSize}))""")
            results.append({'kind':'browser_initial', 'run':turn+1,
                'elapsed_ms':round((time.perf_counter()-started)*1000), 'assets':resources})
        for view, condition in (
            ('inventory', 'state.inventoryStatus==="ready"'),
            ('report', 'state.reportsStatus==="ready"'),
            ('home', 'state.recentMeals.status==="ready"'),
        ):
            started = time.perf_counter()
            page.locator('[data-view-link='+view+']:visible').first.click()
            page.wait_for_function('(()=>{const {state}=globalThis.__performanceClient;return '+condition+'})()', timeout=45000)
            results.append({'kind':'browser_view', 'view':view,
                'elapsed_ms':round((time.perf_counter()-started)*1000)})
        browser.close()
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(results, indent=2), encoding='utf-8')
    for row in results:
        print(json.dumps(row), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--base', required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    try:
        benchmark(args.base.rstrip('/'), args.output)
    except Exception as error:
        print(json.dumps({'kind':'probe_failure', 'error_type':type(error).__name__}))
        raise SystemExit(1)
