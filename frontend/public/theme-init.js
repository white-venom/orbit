// Apply the saved or system theme before first paint to avoid a flash.
// A separate file (not an inline script) so the Content-Security-Policy can stay script-src 'self'.
try {
  var t = localStorage.getItem('orbit-theme')
  if (t !== 'light' && t !== 'dark') t = matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light'
  document.documentElement.dataset.theme = t
} catch (e) {
  document.documentElement.dataset.theme = 'light'
}
