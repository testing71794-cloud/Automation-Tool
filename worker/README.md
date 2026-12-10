# Outbound Windows heartbeat monitor
This is a connectivity monitor, NOT a remote execution dispatcher. Existing local Appium execution is unchanged.
1. Create a dedicated Windows account and restrict ACLs for the config directory to that account and administrators. Copy config.example.json to that directory as config.json; configure the actual HTTPS portal and local paths.
2. On the server configure WORKER_REGISTRATION_SECRET. Set it temporarily on the lab PC in the process environment; run `python agent.py --config <path> --register`, then remove the registration secret from the environment. Do not put tokens in source, logs or shared folders.
3. Verify with `python agent.py --config <path> --once`. The worker lists device inventory and Appium health. ADB failure omits inventory rather than reporting zero connected devices.
4. For persistent logon startup run Install_Heartbeat_Task.ps1 with absolute Python and config paths. The task retries on process failure. It runs at logon, not as a boot-time Windows service. Appium must already be managed independently.
5. Uninstall: stop and unregister the named scheduled task; revoke the worker credentials on the server using your administrator process. Remote job dispatch, restart of Appium/ADB, signed agent updates, and physical validation remain release gates.
