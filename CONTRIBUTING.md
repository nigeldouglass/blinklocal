# Contributing

Bug reports, ideas and fixes are welcome.

## Report a bug

Open an issue with what you did, what you expected and what happened, the camera model, and whether it runs on a Mac, Linux or something else. Relevant lines from `docker compose logs webapp` help. Take out email addresses, camera names, home addresses and tokens first. For a security problem, follow [SECURITY.md](SECURITY.md) instead.

## Change the code

1. For anything large, open an issue first.
2. Keep one change to a pull request, and add or update a test in `server/tests`.
3. Run the tests for what you changed. The README says how.
4. Use made-up names, addresses and pictures in tests and screenshots, never your own cameras.

Two rules protect people's recordings: never call Blink's endpoints that delete clips or format the drive, and run every blinkpy call through `blinkloop`.
