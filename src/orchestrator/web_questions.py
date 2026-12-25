"""Provider transcripts and explicit, scoped response controls on cloud session pages."""

import json
import re
from datetime import datetime, timezone

from orchestrator import cloud_control, cloud_limits, state, web

_SCRIPT = r"""async page => {
  const {provider, id, url, expected, answers} = __CONFIG__;
  const fail = (error, submitted=0) => ({ok:false,error,submitted});
  const same = () => {
    const here = page.url().split(/[?#]/)[0].replace(/\/$/, "");
    return here === url || (provider === 'antigravity' && here === url.replace('/remote/c/', '/remote/'));
  };
  const wait = ms => page.waitForTimeout(ms);
  await page.goto(url,{waitUntil:'domcontentloaded',timeout:30000});
  const selectors = {
    claude:'main [data-transcript-row], main [data-testid="transcript-row"]',
    codex:'main [data-turn-key], main [data-message-author-role], main [data-local-conversation-final-assistant]',
    antigravity:'[data-testid="agent-response"], [data-testid="user-message-content"]'
  };
  const cards = '[data-approval-card-root], [data-request-input-activity-root], [data-testid="question-card"], [data-testid="approval-card"], [data-testid="user-input-request"]';
  const ready = page.locator(selectors[provider]+', '+cards).filter({visible:true});
  if(provider==='codex'){
    await page.waitForFunction(()=>{
      const main=document.querySelector('main');
      return main && !/loading chat/i.test(main.innerText) &&
        (main.querySelector('[data-message-author-role],[data-local-conversation-final-assistant],[data-user-message-bubble],[data-request-input-activity-root],[data-approval-card-root]') ||
         /This chat is archived|chat not found/i.test(main.innerText));
    },null,{timeout:20000}).catch(()=>{});
    if(await page.getByText('This chat is archived',{exact:true}).first().isVisible())
      return fail('This chat is archived. Open it in Codex to restore access to the log.');
  } else await ready.first().waitFor({timeout:20000}).catch(()=>{});
  if (!same()) return fail("The requested session did not open. Check the saved login.");
  await wait(700);
  const transcript = await page.evaluate(sel => {
    const rows = [...document.querySelectorAll(sel)].filter(e=>!e.parentElement.closest(sel));
    const clean = s => s.replace(/[\uE000-\uF8FF]/g,'').replace(/\n{3,}/g,'\n\n').trim();
    const text = rows.map(e=>clean(e.innerText)).filter(Boolean).join('\n\n');
    if (text) return text.slice(-50000);
    const main = document.querySelector('main');
    return main ? clean(main.innerText).slice(-30000) : '';
  },selectors[provider]);
  if (/loading chat|^loading(?:\.\.\.|…)?$/i.test(transcript))
    return fail("The session is still loading. Reload the log.");
  const roots = page.locator(cards).filter({visible:true});
  const get = async () => page.evaluate(selector => {
    const visible = e=>!!e.getClientRects().length && getComputedStyle(e).visibility!=='hidden';
    const label = e=>(e.innerText || e.getAttribute('aria-label') || '').replace(/[\uE000-\uF8FF]/g,'')
      .split(/\n(?:Ctrl|⌘|Cmd|Enter)\b/)[0].trim();
    const groups = [];
    const roots = [...document.querySelectorAll(selector)].filter(visible);
    for(const [index,root] of roots.entries()){
      if(root.parentElement.closest(selector)) continue;
      const counter = [...root.querySelectorAll('*')].filter(e=>!e.children.length && visible(e))
        .map(e=>label(e).match(/^(\d+)\s+of\s+(\d+)$/i)).find(Boolean);
      const step = counter ? +counter[1] : 1;
      const total = counter ? +counter[2] : 1;
      const secret = root.querySelector('input[type=password],input[autocomplete=one-time-code],input[name*=secret i]');
      const chips = '[data-testid="next-step-chip"]';
      const radios = '[role=radio],[role=option],[role=menuitemradio],[role=checkbox],input[type=radio],input[type=checkbox]';
      const buttons = 'button:not([aria-label]):not([data-request-input-dismiss])';
      const scope = root.querySelector(chips) ? chips : root.querySelector(radios) ? radios : buttons;
      const controls = [...root.querySelectorAll(scope)].filter(visible);
      const options = [], positions=[];
      for (const [position,el] of controls.entries()){
        const name = label(el) || el.labels?.[0]?.innerText.trim();
        if(!name || el.disabled || el.getAttribute('aria-disabled')==='true' ||
           /^(previous|next|back|submit|send|dismiss|continue)$/i.test(name)) continue;
        positions.push(position); options.push(name);
      }
      const free = !!root.querySelector('[contenteditable=true][aria-label="Or write your own response"]');
      const context = root.querySelector(chips) ? root.parentElement : root;
      const copy = context.cloneNode(true);
      copy.querySelectorAll('button, input, textarea, [role=radio], [role=option], [role=menuitemradio], [role=checkbox], [contenteditable], [aria-hidden=true], [data-question-actions]').forEach(e=>e.remove());
      copy.querySelectorAll('p,h1,h2,h3,div,span').forEach(e=>e.append(' '));
      const prompt = copy.textContent.replace(/[\uE000-\uF8FF]/g,'').trim().slice(-5000) || root.getAttribute('aria-label') || 'Choose a response';
      const manual = !!secret || /(?:enter|paste|type) (?:your )?(?:password|api key|secret|verification code)/i.test(prompt)
        || !!root.querySelector('input:not([type=radio],[type=checkbox],[type=hidden]),textarea') || (!options.length && !free);
      groups.push({index,scope,positions,q:{prompt,options,step,total,free,manual,
        multiple: !!root.querySelector('[role=checkbox],input[type=checkbox]')}});
    }
    return groups;
  },cards);
  const nav = async step => {
    for(let i=0;i<24;i++){
      const current = await get();
      if(current.length!==1 || current[0].q.step===step) return current;
      const direction = current[0].q.step<step ? 'Next question' : 'Previous question';
      const arrow = roots.getByRole('button',{name:direction,exact:true});
      if(await arrow.count()!==1 || !await arrow.isEnabled()) break;
      await arrow.click({timeout:3000}); await wait(350);
    }
    throw new Error('Cannot navigate all question steps');
  };
  const initial = await get();
  const all = [];
  if(initial.length===1 && initial[0].q.total>1) {
    const first = initial[0].q;
    if(first.total>24) return {...fail('Too many question steps to verify'),text:transcript};
    try {
      for(let i=1;i<=first.total;i++){
        const groups=await nav(i);
        if(groups.length!==1 || groups[0].q.step!==i) return fail('Incomplete question set. Reload the log.');
        all.push(groups[0].q);
      }
      await nav(first.step);
    } catch(e){return {...fail('Could not read all question steps. Check the session.'),text:transcript};}
  } else all.push(...initial.map(g=>g.q));
  if(!answers) return transcript || all.length ? {ok:true,text:transcript,questions:all} : fail('No readable transcript. Check the saved login.');
  const equal = (a,b) => JSON.stringify(a)===JSON.stringify(b);
  if(!equal(all,expected)) return fail("The question set changed. Reload before answering.");
  let submitted=0;
  try {
    for(const [i,q] of all.entries()){
      if(!same() || q.manual) return fail('Session changed or manual input required.',submitted);
      const current = q.total>1 ? await nav(q.step) : await get();
      const matches=current.filter(g=>equal(g.q,q));
      if(matches.length!==1) return fail('Question changed or is ambiguous. Reload the log.',submitted);
      const {index,scope,positions}=matches[0];
      const root=roots.nth(index);
      const answer=answers[i];
      if(!same()) return fail('Session changed.',submitted);
      if(typeof answer==='string'){
        const input=root.locator('[contenteditable=true][aria-label="Or write your own response"]');
        await input.fill(answer,{timeout:3000});
      } else {
        const chosen=q.multiple?answer:[answer];
        const controls=root.locator(scope).filter({visible:true});
        for(const option of (q.multiple ? positions.map((_,j)=>j) : chosen)){
          const control=controls.nth(positions[option]);
          const actual=await control.evaluate(e=>(e.innerText || e.getAttribute('aria-label') || e.labels?.[0]?.innerText || '').replace(/[\uE000-\uF8FF]/g,'').split(/\n(?:Ctrl|⌘|Cmd|Enter)\b/)[0].trim());
          if(!same() || actual!==q.options[option]) return fail('Option changed. Reload the log.',submitted);
          if(q.multiple && (await control.isChecked())===chosen.includes(option)) continue;
          await control.click({timeout:4000});
        }
      }
      await wait(450);
      const remaining = (await get()).filter(g=>equal(g.q,q));
      if(remaining.length===1 && same()){
        const submit = roots.nth(remaining[0].index).getByRole('button',{name:/^(Send|Submit|Continue|Next)$/i});
        if(await submit.count()===1 && await submit.isEnabled()){
          await submit.click({timeout:3500}); await wait(450);
        } else return fail("No enabled submit button. Check the session.",submitted);
      }
      if((await get()).some(g=>equal(g.q,q))) return fail('Could not confirm delivery. Check the session.',submitted);
      submitted++;
    }
    return {ok:true,submitted};
  } catch(e){return fail("Could not verify the next control. Reload before continuing. "+e.message,submitted);}
}"""


def _safe_part(value):
    text = str(value or "")
    if not re.fullmatch(r"[A-Za-z0-9_-]+", text):
        raise ValueError(f"Invalid cloud identifier: {value!r}")
    return text


def log_path(provider, session_id):
    return state.STATE_DIR / "cloud_logs" / _safe_part(provider) / f"{_safe_part(session_id)}.json"


def save_cached_log(provider, session_id, text, questions=None):
    payload = {
        "ok": True,
        "provider": provider,
        "id": session_id,
        "target": f"{provider}:{session_id}",
        "read_at": datetime.now(timezone.utc).isoformat(),
        "text": text or "",
        "questions": questions or [],
    }
    state.write_json(log_path(provider, session_id), payload)
    return payload


def load_cached_log(provider, session_id):
    try:
        data = state.read_json(log_path(provider, session_id))
    except ValueError:
        return None
    return data if isinstance(data, dict) and data.get("text") is not None else None


_CACHE_SCRIPT = r"""async page => {
  const {provider, urls} = __CONFIG__;
  const selectors = {
    claude:'main [data-transcript-row], main [data-testid="transcript-row"]',
    codex:'main [data-turn-key], main [data-message-author-role], main [data-local-conversation-final-assistant]',
    antigravity:'[data-testid="agent-response"], [data-testid="user-message-content"]'
  };
  const sel = selectors[provider];
  const logs = {};
  for (const [id, url] of urls) {
    try {
      await page.goto(url, {waitUntil:'domcontentloaded', timeout:30000});
      if (provider === 'codex') {
        await page.waitForFunction(() => {
          const main = document.querySelector('main');
          return main && !/loading chat/i.test(main.innerText) &&
            (main.querySelector('[data-message-author-role],[data-local-conversation-final-assistant],[data-user-message-bubble],[data-request-input-activity-root],[data-approval-card-root]') ||
             /This chat is archived|chat not found/i.test(main.innerText));
        }, null, {timeout:15000}).catch(() => {});
      } else {
        await page.locator(sel).first().waitFor({timeout:15000}).catch(() => {});
      }
      await page.waitForTimeout(500);
      const text = await page.evaluate(s => {
        const rows = [...document.querySelectorAll(s)].filter(e => !e.parentElement.closest(s));
        const clean = t => t.replace(/[\uE000-\uF8FF]/g, '').replace(/\n{3,}/g, '\n\n').trim();
        const joined = rows.map(e => clean(e.innerText)).filter(Boolean).join('\n\n');
        if (joined) return joined.slice(-50000);
        const main = document.querySelector('main');
        return main ? clean(main.innerText).slice(-30000) : '';
      }, sel);
      if (text && !/loading chat|^loading(?:\.\.\.|…)?$/i.test(text)) logs[id] = text;
    } catch {}
  }
  return {ok:true, logs};
}"""


def cache_provider(provider, tasks):
    """Best-effort transcript cache pass for cloud sessions, keeping previous logs on failure."""
    site, prefix = cloud_limits._SITES[provider]
    urls = [
        (t["id"], prefix + t["id"])
        for t in tasks
        if re.fullmatch(r"[A-Za-z0-9_-]+", t.get("id") or "")
    ]
    if not urls:
        return 0
    cfg = {"provider": provider, "urls": urls}
    result = web.background_script(site, _CACHE_SCRIPT.replace("__CONFIG__", json.dumps(cfg)), timeout_s=30 + 25 * len(urls))
    saved = 0
    for session_id, text in (result.get("logs") or {}).items():
        if text:
            save_cached_log(provider, session_id, text)
            saved += 1
    return saved


def read(target, expected=None, answers=None):
    provider, key = cloud_control.split_target(target)
    site, prefix = cloud_limits._SITES[provider]
    cfg = {"provider": provider, "id": key, "url": prefix + key, "expected": expected, "answers": answers}
    result = web.background_script(site, _SCRIPT.replace("__CONFIG__", json.dumps(cfg)), timeout_s=180)
    if answers is None:
        if result.get("ok"):
            saved = save_cached_log(provider, key, result.get("text") or "", result.get("questions") or [])
            result["read_at"] = saved["read_at"]
        else:
            err = result.get("error") or result.get("reason") or "Session unavailable"
            cached = load_cached_log(provider, key)
            if cached:
                return {**cached, "questions": [], "cached": True, "error": err}
            result.setdefault("error", err)
    elif not result.get("ok"):
        result.setdefault("error", result.get("reason") or "Session unavailable")
    return result
