// uxrec page listener.
//
// Turns DOM events into uxrec event payloads. It does not know how it was
// injected: it reads its options from `globalThis.__uxrecConfig` and hands each
// payload, as a JSON string, to the function named by `config.emit`. The on-site
// recorder provides that function as a CDP binding; a browser extension would
// provide it from a content script.
//
// Payloads carry `ts` (milliseconds since the Unix epoch, from the page clock)
// and frame context. The producer adds `id`, session time `t` and `tab`.
(() => {
  'use strict';

  const G = globalThis;
  if (G.__uxrecListener) return;
  G.__uxrecListener = true;

  const config = Object.assign(
    {
      emit: '__uxrecEmit',
      maskAttribute: 'data-uxrec-mask',
      pointerHz: 0,
      textLimit: 80,
      valueLimit: 2000,
      scrollIdleMs: 150,
      inputIdleMs: 400,
    },
    G.__uxrecConfig || {},
  );

  const isTop = window === window.parent;

  // --- Time ---------------------------------------------------------------------------

  const now = () => performance.timeOrigin + performance.now();

  // The time the input happened, not the time the handler ran: under a busy main
  // thread the two differ, and the video shows the input.
  function eventTime(event) {
    const current = performance.now();
    const stamp = event ? event.timeStamp : 0;
    const usable = stamp > 0 && stamp <= current && current - stamp < 5000;
    return performance.timeOrigin + (usable ? stamp : current);
  }

  // --- Delivery -----------------------------------------------------------------------

  const queue = [];
  let retryTimer = 0;

  function flush() {
    const sink = G[config.emit];
    if (typeof sink !== 'function') return false;
    while (queue.length) {
      const payload = queue.shift();
      try {
        sink(payload);
      } catch (error) {
        // The sink is gone (target detaching); nothing left to deliver to.
      }
    }
    return true;
  }

  function emit(type, ts, fields) {
    const record = Object.assign({ type, ts, url: location.href }, frameContext(), fields);
    queue.push(JSON.stringify(record));
    if (flush()) return;
    if (queue.length > 500) queue.shift();
    if (!retryTimer) {
      retryTimer = setTimeout(() => {
        retryTimer = 0;
        flush();
      }, 100);
    }
  }

  // --- Frames and coordinates ---------------------------------------------------------

  // Offset of this frame's viewport inside the top-level viewport. Only same-origin
  // ancestors can be walked from script; otherwise the producer resolves it.
  function frameOffset() {
    let x = 0;
    let y = 0;
    let view = window;
    try {
      while (view !== view.parent) {
        const owner = view.frameElement;
        if (!owner) return null;
        const rect = owner.getBoundingClientRect();
        x += rect.left + owner.clientLeft;
        y += rect.top + owner.clientTop;
        view = view.parent;
      }
      return { x, y, vw: view.innerWidth, vh: view.innerHeight, dpr: view.devicePixelRatio };
    } catch (error) {
      return null;
    }
  }

  function frameContext() {
    if (isTop) return { top: true, vw: innerWidth, vh: innerHeight, dpr: devicePixelRatio };
    const offset = frameOffset();
    if (!offset) return { top: false, local: true };
    return { top: false, vw: offset.vw, vh: offset.vh, dpr: offset.dpr };
  }

  // Viewport coordinates of a point in this frame. `local: true` in the frame
  // context tells the producer that they are still relative to this frame.
  function toViewport(x, y) {
    if (isTop) return { x: Math.round(x), y: Math.round(y) };
    const offset = frameOffset();
    if (!offset) return { x: Math.round(x), y: Math.round(y) };
    return { x: Math.round(x + offset.x), y: Math.round(y + offset.y) };
  }

  // --- Elements -----------------------------------------------------------------------

  const isElement = (node) => !!node && node.nodeType === 1;

  function composedParent(node) {
    if (node.parentElement) return node.parentElement;
    const root = node.getRootNode ? node.getRootNode() : null;
    return root && root.host ? root.host : null;
  }

  function eventTarget(event) {
    const path = event.composedPath ? event.composedPath() : null;
    const target = path && path.length ? path[0] : event.target;
    return isElement(target) ? target : null;
  }

  const SENSITIVE_AUTOCOMPLETE =
    /(^|\s)(current-password|new-password|one-time-code|cc-number|cc-csc|cc-exp|cc-exp-month|cc-exp-year)(\s|$)/i;
  const passwordFields = new WeakSet();

  // Password fields and elements marked with the mask attribute never log values.
  // A password field stays masked after a "show password" toggle changes its type.
  function isMasked(element) {
    if (!isElement(element)) return false;
    if (passwordFields.has(element)) return true;
    if (element.tagName === 'INPUT') {
      if (element.type === 'password') {
        passwordFields.add(element);
        return true;
      }
      if (SENSITIVE_AUTOCOMPLETE.test(element.getAttribute('autocomplete') || '')) return true;
    }
    for (let node = element; node; node = composedParent(node)) {
      if (node.hasAttribute(config.maskAttribute)) return true;
    }
    return false;
  }

  function clip(text, limit) {
    const flat = String(text == null ? '' : text)
      .replace(/\s+/g, ' ')
      .trim();
    return flat.length > limit ? flat.slice(0, limit - 1) + '…' : flat;
  }

  const refs = new WeakMap();
  let refCount = 0;

  // A per-document handle, so consecutive events on one element can be grouped.
  function refOf(element) {
    let ref = refs.get(element);
    if (!ref) {
      ref = 'e' + ++refCount;
      refs.set(element, ref);
    }
    return ref;
  }

  const ACTIONABLE = [
    'a[href]',
    'button',
    'input',
    'select',
    'textarea',
    'summary',
    'label',
    '[role="button"]',
    '[role="link"]',
    '[role="menuitem"]',
    '[role="tab"]',
    '[role="checkbox"]',
    '[role="radio"]',
    '[role="switch"]',
    '[role="option"]',
    '[contenteditable=""]',
    '[contenteditable="true"]',
  ].join(',');

  // A click usually lands on a span or an icon; the control around it is the target.
  function actionable(element) {
    for (let node = element; node; node = composedParent(node)) {
      if (node.matches(ACTIONABLE)) return node;
    }
    return element;
  }

  const isField = (element) =>
    element.tagName === 'INPUT' ||
    element.tagName === 'TEXTAREA' ||
    element.tagName === 'SELECT' ||
    element.isContentEditable;

  function labelOf(element) {
    const aria = element.getAttribute('aria-label');
    if (aria) return aria;
    if (element.labels && element.labels.length) return element.labels[0].textContent;
    return (
      element.getAttribute('placeholder') ||
      element.getAttribute('title') ||
      element.getAttribute('alt') ||
      ''
    );
  }

  // A hint for analysis. It never contains a field's value.
  function describe(element) {
    if (!isElement(element)) return undefined;
    const tag = element.tagName;
    const hint = { ref: refOf(element), tag };
    const masked = isMasked(element);

    if (element.id) hint.id = clip(element.id, config.textLimit);
    const name = element.getAttribute('name');
    if (name) hint.name = clip(name, config.textLimit);
    const role = element.getAttribute('role');
    if (role) hint.role = role;
    if (tag === 'INPUT' || tag === 'BUTTON') hint.type = element.type;
    if (tag === 'A' && element.href) hint.href = clip(element.href, 300);

    const label = clip(labelOf(element), config.textLimit);
    if (label) hint.label = label;

    if (masked) {
      hint.masked = true;
    } else if (tag === 'INPUT' && ['button', 'submit', 'reset'].includes(element.type)) {
      hint.text = clip(element.value, config.textLimit);
    } else if (!isField(element)) {
      const content = element.textContent || '';
      if (content.length <= 400 || element.matches(ACTIONABLE)) {
        const text = clip(content.slice(0, 400), config.textLimit);
        if (text) hint.text = text;
      }
    }
    return hint;
  }

  function valueFields(element) {
    if (isMasked(element)) return { masked: true };
    const tag = element.tagName;
    if (tag === 'INPUT') {
      if (element.type === 'checkbox' || element.type === 'radio') {
        return { checked: element.checked, value: clip(element.value, config.textLimit) };
      }
      if (element.type === 'file') return { files: element.files ? element.files.length : 0 };
      return { value: String(element.value).slice(0, config.valueLimit) };
    }
    if (tag === 'TEXTAREA') return { value: String(element.value).slice(0, config.valueLimit) };
    if (tag === 'SELECT') {
      const selected = Array.from(element.selectedOptions || [], (option) => option.textContent);
      return {
        value: String(element.value).slice(0, config.valueLimit),
        text: clip(selected.join(', '), config.textLimit),
      };
    }
    if (element.isContentEditable) {
      return { value: String(element.innerText || '').slice(0, config.valueLimit) };
    }
    return {};
  }

  // --- Pointer ------------------------------------------------------------------------

  const BUTTONS = ['left', 'middle', 'right'];
  let lastPointer = null;
  let lastSample = 0;
  let lastLabelClick = null;

  function pointerFields(event, target) {
    // A click from the keyboard or from assistive technology has no position.
    if (event.detail === 0 && event.clientX === 0 && event.clientY === 0 && target) {
      const rect = target.getBoundingClientRect();
      return Object.assign(toViewport(rect.left + rect.width / 2, rect.top + rect.height / 2), {
        synthetic: true,
      });
    }
    return toViewport(event.clientX, event.clientY);
  }

  function onPointerAction(type) {
    return (event) => {
      if (!event.isTrusted) return;
      if (type === 'click' && event.button !== 0 && event.button !== 1) return;
      flushPending();

      const origin = eventTarget(event);
      const target = origin ? actionable(origin) : null;

      // Clicking a label makes the browser click its control as well; that second
      // click is not a second action.
      if (type === 'click' && lastLabelClick && lastLabelClick.control === origin) {
        const repeated = event.timeStamp - lastLabelClick.at < 100;
        lastLabelClick = null;
        if (repeated) return;
      }
      if (type === 'click' && target && target.tagName === 'LABEL' && target.control) {
        lastLabelClick = { control: target.control, at: event.timeStamp };
      }

      emit(
        type,
        eventTime(event),
        Object.assign(pointerFields(event, target), {
          button: BUTTONS[event.button] || 'left',
          target: describe(target),
        }),
      );
    };
  }

  function onMouseMove(event) {
    if (!event.isTrusted) return;
    lastPointer = { x: event.clientX, y: event.clientY };
    if (config.pointerHz <= 0) return;
    const current = performance.now();
    if (current - lastSample < 1000 / config.pointerHz) return;
    lastSample = current;
    emit('pointer', eventTime(event), toViewport(event.clientX, event.clientY));
  }

  // --- Scroll -------------------------------------------------------------------------

  // A scroll gesture fires many events; one record per gesture, stamped at its start.
  let scrollBurst = null;

  // Where each scroller rested last. The first scroll event of a gesture already
  // reports a moved position, so the distance is measured from here.
  const scrollOrigins = new WeakMap();
  scrollOrigins.set(document, { x: scrollX, y: scrollY });

  function scrollPosition(scroller) {
    return scroller ? { x: scroller.scrollLeft, y: scroller.scrollTop } : { x: scrollX, y: scrollY };
  }

  function onScroll(event) {
    const scroller = isElement(event.target) ? event.target : null;
    if (scrollBurst && scrollBurst.scroller !== scroller) finishScroll();
    const position = scrollPosition(scroller);
    if (!scrollBurst) {
      scrollBurst = {
        scroller,
        start: eventTime(event),
        from: scrollOrigins.get(scroller || document) || { x: 0, y: 0 },
        timer: 0,
      };
    }
    scrollBurst.to = position;
    scrollBurst.end = now();
    clearTimeout(scrollBurst.timer);
    scrollBurst.timer = setTimeout(finishScroll, config.scrollIdleMs);
  }

  function finishScroll() {
    const burst = scrollBurst;
    if (!burst) return;
    scrollBurst = null;
    clearTimeout(burst.timer);
    scrollOrigins.set(burst.scroller || document, burst.to);

    const fields = {
      dx: Math.round(burst.to.x - burst.from.x),
      dy: Math.round(burst.to.y - burst.from.y),
      scroll_x: Math.round(burst.to.x),
      scroll_y: Math.round(burst.to.y),
      duration_ms: Math.round(burst.end - burst.start),
    };
    if (lastPointer) Object.assign(fields, toViewport(lastPointer.x, lastPointer.y));
    if (burst.scroller) fields.target = describe(burst.scroller);
    emit('scroll', burst.start, fields);
  }

  // --- Keys and values ----------------------------------------------------------------

  function onKeyDown(event) {
    if (!event.isTrusted) return;
    if (event.key === 'Process' || event.isComposing) return;
    const target = eventTarget(event);
    const fields = { target: describe(target) };

    // In a masked field only the fact that a key was pressed is recorded.
    if (isMasked(target)) {
      fields.masked = true;
    } else {
      fields.key = event.key;
      fields.code = event.code;
      const modifiers = ['Control', 'Alt', 'Shift', 'Meta'].filter((name) =>
        event.getModifierState(name),
      );
      if (modifiers.length) fields.modifiers = modifiers;
    }
    if (event.repeat) fields.repeat = true;
    emit('key', eventTime(event), fields);
  }

  // Typing fires one input event per keystroke; one record per pause carries the value.
  const pendingInputs = new Map();

  function onInput(event) {
    const element = eventTarget(event);
    if (!element) return;
    let pending = pendingInputs.get(element);
    if (!pending) {
      pending = { timer: 0 };
      pendingInputs.set(element, pending);
    }
    pending.at = eventTime(event);
    clearTimeout(pending.timer);
    pending.timer = setTimeout(() => finishInput(element), config.inputIdleMs);
  }

  function finishInput(element) {
    const pending = pendingInputs.get(element);
    if (!pending) return;
    pendingInputs.delete(element);
    clearTimeout(pending.timer);
    emit('input', pending.at, Object.assign({ target: describe(element) }, valueFields(element)));
  }

  function onChange(event) {
    const element = eventTarget(event);
    if (!element) return;
    finishInput(element);
    emit('change', eventTime(event), Object.assign({ target: describe(element) }, valueFields(element)));
  }

  function onSubmit(event) {
    flushPending();
    emit('submit', eventTime(event), { target: describe(eventTarget(event)) });
  }

  function onFocusIn(event) {
    const element = eventTarget(event);
    if (!element || element === document.body) return;
    emit('focus', eventTime(event), { target: describe(element) });
  }

  function onFocusOut(event) {
    const element = eventTarget(event);
    if (element) finishInput(element);
  }

  // --- Viewport -----------------------------------------------------------------------

  let resizeTimer = 0;

  function onResize() {
    clearTimeout(resizeTimer);
    resizeTimer = setTimeout(() => emit('resize', now(), {}), 200);
  }

  // Records held back for coalescing go out before a record that must follow them.
  function flushPending() {
    finishScroll();
    for (const element of Array.from(pendingInputs.keys())) finishInput(element);
  }

  // --- Wiring -------------------------------------------------------------------------

  const listen = (type, handler) =>
    window.addEventListener(type, handler, { capture: true, passive: true });

  listen('click', onPointerAction('click'));
  listen('auxclick', onPointerAction('click'));
  listen('dblclick', onPointerAction('dblclick'));
  listen('contextmenu', onPointerAction('contextmenu'));
  listen('mousemove', onMouseMove);
  listen('scroll', onScroll);
  listen('keydown', onKeyDown);
  listen('input', onInput);
  listen('change', onChange);
  listen('submit', onSubmit);
  listen('focusin', onFocusIn);
  listen('focusout', onFocusOut);
  listen('pagehide', flushPending);
  if (isTop) listen('resize', onResize);
})();
