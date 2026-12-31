"""Take the USB drive out of the sync module safely, and put it back.

    from .usbdrive import register as register_usbdrive

    register_usbdrive(app, session, clip_store)     # in main.py's lifespan

  store.py    which drives are ejected (data/usb_drive.json)
  watch.py    keeps blinkpy off an ejected drive, and notices one that
              is back in use without anyone having pressed Mount
  service.py  the two commands, one at a time
  router.py   /api/usb-drive, admin only

The only commands sent to the drive are eject and mount. Nothing here
may ever erase it, and test_usbdrive.py checks that for the whole app.
"""



def register(app, session, clip_store):
    # Imported here because the clip library uses store and watch, and
    # these two use the clip library.
    from .router import create_router
    from .service import Controller

    def recording():
        live = getattr(app.state, "liveview", None)
        return bool(live and live.status().get("recording"))

    controller = Controller(session, clip_store, recording)
    app.state.usb_drive = controller
    app.include_router(create_router(controller))
    return controller
