/** Leaves the app for another address. Only a web address: never javascript: or data:. */
export function goTo(url: string) {
  if (/^https?:\/\//i.test(url)) window.location.assign(url);
}
