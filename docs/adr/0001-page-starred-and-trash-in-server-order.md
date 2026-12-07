# Page Starred and Trash in server order

Starred and Trash used to download every cursor page before the first results could display in the selected order. The website opts into globally sorted pages and fetches its exact count separately so the first page can be used immediately. The existing API keeps its default ordering and cursor contract.

## Follow-up decision

If Next discovers that the catalog changed, refresh page one automatically.
Keep the current rows and selection usable during the refresh. Clear the
selection when the new first page appears. If the refresh fails, retain the
current page and offer Retry.

Background updates leave visited pages in place. A confirmed change to the
listing refreshes page one. Going back while Next is loading cancels the
pending request and returns to the cached previous page.
