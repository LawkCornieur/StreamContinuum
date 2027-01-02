import xbmc
import xbmcgui
import xbmcaddon
import xbmcvfs
import os
import sys
import time

ADDON_ROOT = os.path.dirname(__file__)
sys.path.append(ADDON_ROOT)
sys.path.append(os.path.join(ADDON_ROOT, 'resources', 'lib'))

import history
import webshare
import sync

ADDON = xbmcaddon.Addon()

def check_sync_history_bg(force=True, reason="service_startup"):
    try:
        if ADDON.getSettingBool('ws_auto_sync') and ADDON.getSetting('ws_username') and ADDON.getSetting('ws_password'):
            xbmc.log(f"StreamContinuum Service: Syncing history with Webshare in background (reason='{reason}')...", xbmc.LOGINFO)
            return sync.sync_history(silent=True, force=force, reason=reason)
    except Exception as e:
        xbmc.log(f"StreamContinuum Service: Background history sync failed: {e}", xbmc.LOGWARNING)
    return False

def check_webshare_vip_bg():
    try:
        if ADDON.getSetting('ws_username') and ADDON.getSetting('ws_password'):
            xbmc.log("StreamContinuum Service: Updating Webshare VIP status in background...", xbmc.LOGDEBUG)
            webshare.check_vip_status()
    except Exception as e:
        xbmc.log(f"StreamContinuum Service: Background Webshare VIP check failed: {e}", xbmc.LOGWARNING)

def check_new_episodes_bg():
    try:
        xbmc.log("StreamContinuum Service: Checking for new aired episodes in history on background...", xbmc.LOGINFO)
        updated = history.check_and_update_next_episodes(force=True)
        if updated:
            xbmc.log("StreamContinuum Service: New episodes detected and added to watchlist.", xbmc.LOGINFO)
    except Exception as e:
        xbmc.log(f"StreamContinuum Service: Background episode check failed: {e}", xbmc.LOGWARNING)

if __name__ == '__main__':
    monitor = xbmc.Monitor()
    window = xbmcgui.Window(10000)
    window.setProperty(sync.SERVICE_RUNNING_PROP, '1')
    try:
        if not monitor.waitForAbort(1):
            if ADDON.getSettingBool('enable_welcome_melody'):
                melody_path = os.path.join(ADDON.getAddonInfo('path'), 'resources', 'media', 'welcome.mp3')
                profile_dir = xbmcvfs.translatePath(ADDON.getAddonInfo('profile'))
                profile_melody = os.path.join(profile_dir, 'welcome.mp3')

                if os.path.exists(melody_path):
                    if not os.path.exists(profile_dir):
                        os.makedirs(profile_dir)
                    try:
                        xbmcvfs.copy(melody_path, profile_melody)
                        xbmc.log("StreamContinuum: Playing welcome melody.", xbmc.LOGINFO)
                        xbmc.executebuiltin('PlayMedia("{}")'.format(profile_melody))
                    except Exception as e:
                        xbmc.log(f"StreamContinuum: Failed to copy/play welcome melody - {e}", xbmc.LOGERROR)
            
            if ADDON.getSettingBool('auto_start'):
                addon_id = ADDON.getAddonInfo('id')
                xbmc.log("StreamContinuum: Auto-starting main addon window.", xbmc.LOGINFO)
                xbmc.executebuiltin(f'ActivateWindow(Videos, plugin://{addon_id}/, return)')

            if not monitor.waitForAbort(5):
                sync.consume_sync_request()
                synced = check_sync_history_bg(force=True, reason="service_startup")
                if not synced:
                    check_new_episodes_bg()
                check_webshare_vip_bg()

            last_periodic_ts = time.time()
            while not monitor.abortRequested():
                if monitor.waitForAbort(1):
                    break

                queued = sync.consume_sync_request(min_delay_sec=2)
                if queued:
                    req_force, req_reason = queued
                    check_sync_history_bg(force=req_force, reason=req_reason)

                now = time.time()
                if (now - last_periodic_ts) >= 14400:
                    last_periodic_ts = now
                    synced = check_sync_history_bg(force=True, reason="service_periodic")
                    if not synced:
                        check_new_episodes_bg()
                    check_webshare_vip_bg()
    finally:
        try:
            window.clearProperty(sync.SERVICE_RUNNING_PROP)
        except Exception:
            pass
