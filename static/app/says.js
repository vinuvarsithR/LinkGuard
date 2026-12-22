// What each finding means, in words for the person who owns the document. New findings fall back to the server's name.
const SAYS = {
  OK: ['Works', 'It opens normally.'],
  REDIRECT_OK: ['Works, but has moved', 'It still opens, but the site has moved the page. A new address in the document saves the detour, and the detour may not last.'],
  INVALID_URL: ['Not a usable address', 'This is not a complete web address, so it leads nowhere.'],
  DNS_FAILURE: ['Site no longer exists', 'There is no website at this name any more.'],
  CONNECTION_FAILURE: ['Site does not answer', 'The website did not answer, although the internet connection was fine.'],
  TIMEOUT: ['Too slow to answer', 'The website did not answer in time, twice. It may be down for good or only slow.'],
  SSL_ERROR: ['Unsafe certificate', 'The site’s security certificate is not valid, so browsers warn people away from it.'],
  HARD_BROKEN: ['Page is gone', 'The website answers that this page does not exist.'],
  SERVER_ERROR: ['Site has an error', 'The website answers with an error of its own.'],
  LOCAL_MISSING: ['File is missing', 'The link points to a file that is not there.'],
  BLOCKED: ['Could not look inside', 'The site turns away automatic checks, often because the page needs a login. Open it yourself to be sure.'],
  PARKED: ['Site is up for sale', 'The site’s name was given up and now shows a for-sale page.'],
  REDIRECT_HOMEPAGE: ['Ends at the front page', 'The page is gone. The site sends people to its front page instead.'],
  REDIRECT_SECTION: ['Ends at a general page', 'The page is gone. The site sends people to a general section instead.'],
  OFF_TOPIC: ['Leads to another site', 'The address now belongs to someone else and shows something unrelated.'],
  SOFT_404: ['Shows “not found”', 'The page is gone, but the site reports that all is well, so simple link checkers miss it.'],
  NOT_CHECKED: ['Not a web page', 'An email address or a jump inside the document. It is listed, not checked.'],
  OFFLINE: ['Not checked, no internet', 'There was no internet when this link was due. It was not marked as broken.'],
};
export const short = l => (SAYS[l.label] || [l.name])[0];
export function long(l) {
  if (l.label === 'BLOCKED' && /javascript/i.test(l.rule || '')) return 'The page is built with JavaScript and there is no browser for LinkGuard to open it with. Open it yourself to be sure.';
  return (SAYS[l.label] || [0, l.rule || ''])[1];
}
