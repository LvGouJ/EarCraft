"use strict";

(() => {
  const figure = (body) => `<svg viewBox="0 0 112 76" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="2.8" stroke-linecap="round" stroke-linejoin="round">
    <path d="M12 66h88" opacity=".28"/>${body}</svg>`;
  window.EarCraftSVGs = Object.freeze({
    sit_down: {
      title: "坐下",
      svg: figure(`<path d="M36 62V28m0 20h28v14" opacity=".52"/>
        <circle cx="49" cy="20" r="6"/><path d="M48 28l-2 19h17l6 15h8M48 32l9 9h11"/>
        <path class="arrow" d="M86 22v24m-7-7 7 7 7-7"/>`),
    },
    stand_up: {
      title: "站起来",
      svg: figure(`<path d="M28 62V32m0 15h16v15" opacity=".52"/>
        <circle cx="58" cy="17" r="6"/><path d="M58 25v18m-8 20 8-20 8 20M48 40l10-12 10 12"/>
        <path class="arrow" d="M86 47V23m-7 7 7-7 7 7"/>`),
    },
    open_window: {
      title: "打开窗户",
      svg: figure(`<path d="M22 15h58v44H22zM51 15v44M24 37h27" opacity=".55"/>
        <path d="m51 15 36-6v54l-36-4m2-22 33-2"/>
        <path class="arrow" d="M58 48c8 1 13 1 20-3m-7-2 7 2-3 6"/>`),
    },
    close_door: {
      title: "关门",
      svg: figure(`<path d="M28 63V12h39v51M34 63V17h28v46" opacity=".55"/>
        <path d="m34 17 24 7v33l-24 6m17-23h2"/>
        <path class="arrow" d="M88 34c-4 10-10 13-20 14m6-7-6 7 7 4"/>`),
    },
  });
})();
