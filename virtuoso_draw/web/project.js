// Keep project selection local to the tab, including SSE and every editor API.
(() => {
  const project = new URLSearchParams(location.search).get('project');
  if (!project) return;
  const scoped = value => {
    const url = new URL(value, location.href);
    if (url.origin === location.origin && url.pathname.startsWith('/api/')) url.searchParams.set('project', project);
    return url.toString();
  };
  const fetchOriginal = window.fetch.bind(window);
  window.fetch = (input, init) => fetchOriginal(typeof input === 'string' || input instanceof URL ? scoped(input) : input, init);
  const Events = window.EventSource;
  window.EventSource = class extends Events { constructor(url, options) { super(scoped(url), options); } };
})();
