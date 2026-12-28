"""An opt-in speed check that answers "why is my TGDrive slow?".

``python -m tgdrive.speedcheck`` and the Performance page both ask the running app
to do the work, because only the app may use its Telegram accounts and database.
Nothing here is loaded before somebody starts a check, except the routes in
``api`` and the token file in ``local_access``.
"""
