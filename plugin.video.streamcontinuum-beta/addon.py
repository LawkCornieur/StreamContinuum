import sys
import os
import time
import xbmc
import xbmcgui
import xbmcplugin
import xbmcaddon
import urllib.parse
import re
import datetime

ADDON_ROOT = os.path.dirname(__file__)
sys.path.append(ADDON_ROOT)
sys.path.append(os.path.join(ADDON_ROOT, 'resources', 'lib'))

import trakt
import webshare
try:
    import tmdb as tmdb_module
except Exception as _tmdb_e:
    xbmc.log(f"StreamContinuum: TMDb module import failed: {_tmdb_e}", xbmc.LOGWARNING)
    tmdb_module = None

ADDON = xbmcaddon.Addon()
try:
    HANDLE = int(sys.argv[1])
except (IndexError, ValueError):
    HANDLE = -1
ADDON_PATH = ADDON.getAddonInfo('path')
_trakt_cache = {}
_trakt_meta_cache = {}

def _is_trakt_enabled():
    return bool(ADDON.getSettingBool('enable_trakt_menu') and ADDON.getSetting('trakt_token'))

def get_asset(name):
    if name in ['icon.png', 'fa.png']:
        return os.path.join(ADDON_PATH, 'resources', name)
    return os.path.join(ADDON_PATH, 'resources', 'media', name)

def get_trakt_localized(trakt_id, media_type, season_num=None, episode_num=None):
    global _trakt_meta_cache
    if not trakt_id:
        return {}

    if media_type == 'season' and season_num is not None:
        cache_key = f"{media_type}_{trakt_id}_S{season_num}"
    elif media_type == 'episode' and season_num is not None and episode_num is not None:
        cache_key = f"{media_type}_{trakt_id}_S{season_num}E{episode_num}"
    else:
        cache_key = f"{media_type}_{trakt_id}"

    if cache_key in _trakt_meta_cache:
        return _trakt_meta_cache[cache_key]

    try:
        result = trakt.get_localized_metadata(trakt_id, media_type, season_num, episode_num, id_type='trakt')
        if result:
            _trakt_meta_cache[cache_key] = result
            return result
    except Exception as e:
        xbmc.log(f"StreamContinuum: Trakt localized fetch error: {e}", xbmc.LOGWARNING)

    _trakt_meta_cache[cache_key] = {}
    return {}

def _apply_watched_state(list_item, info_tag, is_watched):
    if is_watched:
        info_tag.setPlaycount(1)
        try:
            list_item.setInfo('video', {'playcount': 1, 'overlay': 7})
        except Exception:
            pass
    else:
        info_tag.setPlaycount(0)
        try:
            list_item.setInfo('video', {'playcount': 0, 'overlay': 0})
        except Exception:
            pass

def _count_watched_episodes_in_season(watched_ep_codes, season_num):
    if not watched_ep_codes:
        return 0
    ep_nums = set()
    for code in watched_ep_codes:
        m = re.match(r'^S(\d+)E(\d+)$', str(code or '').strip(), re.IGNORECASE)
        if m and int(m.group(1)) == int(season_num) and int(m.group(2)) > 0:
            ep_nums.add(int(m.group(2)))
    return len(ep_nums)

def _make_media_list_item(label, year, plot, genres_str, rating, runtime_min, poster, fanart, media_type='movie', is_watched=False):
    list_item = xbmcgui.ListItem(label=label)
    art = {}
    if poster:
        if media_type != 'episode':
            art['poster'] = poster
        art['thumb'] = poster
        art['icon'] = poster
    else:
        art['icon'] = 'DefaultMovies.png' if media_type == 'movie' else 'DefaultTVShows.png'
        art['thumb'] = art['icon']
    art['fanart'] = fanart if fanart else get_asset('fa.png')
    list_item.setArt(art)
    info_tag = list_item.getVideoInfoTag()
    info_tag.setTitle(label)
    info_tag.setMediaType(media_type)
    _apply_watched_state(list_item, info_tag, is_watched)
    if plot:
        info_tag.setPlot(str(plot))
    if year:
        try:
            info_tag.setYear(int(str(year)[:4]))
        except (ValueError, TypeError):
            pass
    if genres_str:
        genres_list = [g.strip() for g in str(genres_str).replace('/', ',').split(',') if g.strip()]
        if genres_list:
            info_tag.setGenres(genres_list)
    if rating:
        try:
            r_val = float(rating)
            if r_val > 0:
                try:
                    info_tag.setRating(r_val, default=True)
                except TypeError:
                    info_tag.setRating(r_val)
                try:
                    list_item.setInfo('video', {'rating': r_val})
                except Exception:
                    pass
        except (ValueError, TypeError):
            pass
    if runtime_min:
        try:
            rt_val = int(runtime_min)
            if rt_val > 0:
                info_tag.setDuration(rt_val * 60)
        except (ValueError, TypeError):
            pass
    return list_item

def check_vip_warning():
    """
    Ověří stav Webshare VIP při spuštění doplňku (vstupu do hlavní nabídky).
    Pokud zbývá méně než 10 dní nebo VIP již vypršelo, zobrazí varovnou notifikaci.
    Zahrnuje ochranu proti opakovanému zobrazování při návratech do menu v jedné relaci.
    """
    try:
        username = ADDON.getSetting('ws_username')
        password = ADDON.getSetting('ws_password')
        if not username or not password:
            return

        window = xbmcgui.Window(10000)
        now = time.time()
        last_warn = window.getProperty('streamcontinuum_vip_warn_time')
        if last_warn:
            try:
                # Nezobrazovat častěji než jednou za 2 hodiny v rámci běžícího Kodi
                if 0 <= now - float(last_warn) < 7200:
                    return
            except (ValueError, TypeError):
                pass

        # Zkontrolujeme, zda máme čerstvý stav v nastavení (mladší 4 hodin), jinak se dotážeme API
        last_check_ts = ADDON.getSetting('ws_vip_last_check_ts')
        need_fetch = True
        if last_check_ts:
            try:
                if 0 <= now - float(last_check_ts) < 14400:
                    need_fetch = False
            except (ValueError, TypeError):
                need_fetch = True

        if need_fetch:
            info = webshare.check_vip_status()
        else:
            is_vip = ADDON.getSettingBool('ws_vip_is_active')
            try:
                days = int(ADDON.getSetting('ws_vip_days_num') or '0')
            except (ValueError, TypeError):
                days = 0
            info = {
                'status': 'ok' if is_vip else 'expired',
                'logged_in': True,
                'vip': is_vip,
                'vip_days': days,
                'vip_until': ''
            }

        st = info.get('status')
        if st == 'auth_failed':
            window.setProperty('streamcontinuum_vip_warn_time', str(now))
            xbmcgui.Dialog().notification("Webshare", ADDON.getLocalizedString(30176), xbmcgui.NOTIFICATION_ERROR, 5000)
            return

        vip_active = info.get('vip', False)
        vip_days = info.get('vip_days', 0)

        if not vip_active or vip_days <= 0:
            window.setProperty('streamcontinuum_vip_warn_time', str(now))
            xbmcgui.Dialog().notification(
                "Webshare VIP",
                ADDON.getLocalizedString(30178),
                xbmcgui.NOTIFICATION_ERROR,
                7000
            )
        elif vip_days < 10:
            window.setProperty('streamcontinuum_vip_warn_time', str(now))
            msg = f"{ADDON.getLocalizedString(30177)} ({vip_days} dní)"
            xbmcgui.Dialog().notification(
                "Webshare VIP",
                msg,
                xbmcgui.NOTIFICATION_WARNING,
                6000
            )
    except Exception as e:
        xbmc.log(f"StreamContinuum: check_vip_warning error: {e}", xbmc.LOGWARNING)

def list_categories():
    xbmc.log(f"StreamContinuum: list_categories started.", xbmc.LOGINFO)
    xbmcplugin.setPluginCategory(HANDLE, 'StreamContinuum')
    xbmcplugin.setContent(HANDLE, 'files')

    trakt_token = ADDON.getSetting('trakt_token')
    enable_trakt_menu = ADDON.getSettingBool('enable_trakt_menu')
    main_fanart = get_asset('fa.png')

    items = [
        (ADDON.getLocalizedString(30052), 'search_prompt', 'DefaultAddonsSearch.png', get_asset('fa-ws.png'), '#012a39'),
        (ADDON.getLocalizedString(30053), 'history', 'DefaultHistory.png', get_asset('fa-history.png'), '#cc9900'),
        (ADDON.getLocalizedString(30051), 'watchlist', 'DefaultWatchlist.png', get_asset('fa-watchlist.jpg'), '#e50914')
    ]

    if trakt_token and enable_trakt_menu:
        items.append((ADDON.getLocalizedString(30119), 'trakt_menu', 'DefaultAddonVideo.png', get_asset('fa-trakt.png'), '#9f42c6'))

    items.append((ADDON.getLocalizedString(30099), 'tmdb_menu', 'DefaultAddonVideo.png', main_fanart, '#01b4e4'))
    items.append((ADDON.getLocalizedString(30054), 'settings', 'DefaultAddonSettings.png', main_fanart, None))
    
    item_count = 0

    for label, action, icon, fanart, color in items:
        try:
            display_label = f"[COLOR {color}]{label}[/COLOR]" if color else label
            list_item = xbmcgui.ListItem(label=display_label)
            list_item.setArt({'icon': icon, 'thumb': icon, 'fanart': fanart})
            
            url = f"{sys.argv[0]}?action={action}"
            is_folder = False if action in ('settings', 'search_prompt') else True
                
            success = xbmcplugin.addDirectoryItem(HANDLE, url, list_item, isFolder=is_folder)
            if success:
                item_count += 1
            else:
                xbmc.log(f"StreamContinuum: Failed to add directory item '{label}' for action '{action}'. HANDLE={HANDLE}", xbmc.LOGERROR)
        except Exception as e:
            xbmc.log(f"StreamContinuum: Error adding directory item '{label}': {e}", xbmc.LOGERROR)
    
    if item_count == 0:
        xbmcgui.Dialog().notification("StreamContinuum", ADDON.getLocalizedString(30129), xbmcgui.NOTIFICATION_WARNING, 5000)
    
    xbmcplugin.endOfDirectory(HANDLE, succeeded=True if item_count > 0 else False)
    xbmc.log(f"StreamContinuum: list_categories finished with {item_count} items.", xbmc.LOGINFO)

def trakt_menu():
    xbmcplugin.setPluginCategory(HANDLE, ADDON.getLocalizedString(30119))
    fanart = get_asset('fa-trakt.png')
    items = [
        (ADDON.getLocalizedString(30050), 'trakt_playback&offset=0', 'DefaultRecentlyAddedEpisodes.png'),
        (ADDON.getLocalizedString(30051), 'trakt_watchlist', 'DefaultWatchlist.png'),
        ('Katalog', 'trakt_discover_menu', 'DefaultAddonVideo.png'),
        (ADDON.getLocalizedString(30067), 'trakt_search_menu', 'DefaultAddonsSearch.png'),
    ]
    for label, action, icon in items:
        url = f"{sys.argv[0]}?action={action}"
        list_item = xbmcgui.ListItem(label=f"[COLOR #9f42c6]{label}[/COLOR]")
        list_item.setArt({'icon': icon, 'thumb': icon, 'fanart': fanart})
        xbmcplugin.addDirectoryItem(HANDLE, url, list_item, isFolder=True)
    xbmcplugin.endOfDirectory(HANDLE)

def search_prompt():
    keyboard = xbmc.Keyboard('', ADDON.getLocalizedString(30057))
    keyboard.doModal()
    if keyboard.isConfirmed():
        query = keyboard.getText().strip()
        if query:
            xbmc.executebuiltin(f'Container.Update({sys.argv[0]}?action=search&query={urllib.parse.quote_plus(query)})')

def _build_search_url(query, en_query=None, tmdb_id=None, media_type=None):
    url = f"{sys.argv[0]}?action=search&query={urllib.parse.quote_plus(query or '')}"
    if en_query:
        url += f"&en_query={urllib.parse.quote_plus(en_query)}"
    if tmdb_id and str(tmdb_id).strip().lower() not in ('none', '', '0'):
        url += f"&tmdb_id={urllib.parse.quote_plus(str(tmdb_id))}"
    if media_type:
        url += f"&media_type={urllib.parse.quote_plus(str(media_type))}"
    return url

def _normalize_compare_query(q):
    return re.sub(r'\s+', ' ', str(q or '').strip()).lower()

def _build_english_search_query(query, en_title):
    if not en_title:
        return None
    import history
    clean_en = history.sanitize_title(en_title)
    if not clean_en or history.has_non_latin(clean_en):
        return None
    if query:
        _, s_num, e_num, _ = history.parse_episode_info(query)
        if s_num is not None and e_num is not None:
            return f"{clean_en} S{s_num:02d}E{e_num:02d}"
        m_yr = re.search(r'\b((?:19|20)\d{2})\s*$', str(query).strip())
        if m_yr:
            yr_str = m_yr.group(1)
            if not re.search(rf'\b{yr_str}\s*$', clean_en):
                return f"{clean_en} {yr_str}"
    return clean_en

def _resolve_english_search_query(query, en_query=None, tmdb_id=None, media_type=None):
    if not query:
        return None
    import history
    candidate_en = None
    if en_query and str(en_query).strip():
        clean_cand = history.sanitize_title(en_query)
        if clean_cand and not history.has_non_latin(clean_cand):
            candidate_en = clean_cand

    if not candidate_en:
        clean_tid = None
        if tmdb_id and str(tmdb_id).strip().lower() not in ('none', '', '0'):
            try:
                clean_tid = int(tmdb_id)
            except (ValueError, TypeError):
                clean_tid = None
        m_type = media_type
        if not clean_tid:
            try:
                hist_item = history.get_history_item(query)
                if hist_item and hist_item.get('tmdb_id'):
                    clean_tid = int(hist_item.get('tmdb_id'))
                    if not m_type:
                        m_type = 'tv' if (hist_item.get('media_type') in ('tvshow', 'tv', 'show') or history.is_series(query)) else 'movie'
            except Exception:
                clean_tid = None
        if clean_tid and tmdb_module and hasattr(tmdb_module, 'get_english_title'):
            if not m_type:
                m_type = 'tv' if history.is_series(query) else 'movie'
            try:
                en_title = tmdb_module.get_english_title(clean_tid, m_type)
                if en_title:
                    candidate_en = _build_english_search_query(query, en_title)
            except Exception as e:
                xbmc.log(f"StreamContinuum: Error resolving English title for search '{query}': {e}", xbmc.LOGWARNING)

    if candidate_en and _normalize_compare_query(candidate_en) != _normalize_compare_query(query):
        return candidate_en
    return None

def search(query=None, en_query=None, tmdb_id=None, media_type=None):
    if not query:
        keyboard = xbmc.Keyboard('', ADDON.getLocalizedString(30057))
        keyboard.doModal()
        if keyboard.isConfirmed() and keyboard.getText():
            query = keyboard.getText().strip()
        if not query:
            if HANDLE >= 0:
                try:
                    xbmcplugin.endOfDirectory(HANDLE, succeeded=False)
                except Exception:
                    pass
            return

    if query:
        xbmcplugin.setPluginCategory(HANDLE, f"{ADDON.getLocalizedString(30052)}: {query}")
        results = webshare.search(query)

        edit_label = f"[COLOR #01b4e4]{ADDON.getLocalizedString(30087)} ({query})...[/COLOR]"
        edit_url = f"{sys.argv[0]}?action=search_prefill&query={urllib.parse.quote_plus(query)}"
        edit_item = xbmcgui.ListItem(label=edit_label)
        edit_item.setArt({'icon': 'DefaultAddonsSearch.png', 'thumb': 'DefaultAddonsSearch.png', 'fanart': get_asset('fa-ws.png')})
        xbmcplugin.addDirectoryItem(HANDLE, edit_url, edit_item, isFolder=False)

        resolved_en_query = _resolve_english_search_query(query, en_query=en_query, tmdb_id=tmdb_id, media_type=media_type)
        if resolved_en_query:
            en_label = f"[COLOR #01b4e4]{ADDON.getLocalizedString(30201)} ({resolved_en_query})[/COLOR]"
            en_url = _build_search_url(resolved_en_query)
            en_item = xbmcgui.ListItem(label=en_label)
            en_item.setArt({'icon': 'DefaultAddonsSearch.png', 'thumb': 'DefaultAddonsSearch.png', 'fanart': get_asset('fa-ws.png')})
            xbmcplugin.addDirectoryItem(HANDLE, en_url, en_item, isFolder=True)

        if not results:
            xbmcgui.Dialog().notification("StreamContinuum", ADDON.getLocalizedString(30058), xbmcgui.NOTIFICATION_INFO, 3000)
            if HANDLE >= 0:
                xbmcplugin.endOfDirectory(HANDLE, succeeded=True)
            return

        optimize_results = ADDON.getSetting('optimize_results') == 'true'
        
        for item in results:
            url = f"{sys.argv[0]}?action=play&ident={item['ident']}&query={urllib.parse.quote_plus(query)}&title={urllib.parse.quote_plus(item['name'])}"
            size_mb = item['size'] / (1024 * 1024)
            size_str = f"{round(size_mb / 1024, 2)} GB" if size_mb > 1000 else f"{round(size_mb, 2)} MB"
            
            name = item['name']
            ext = ""
            if optimize_results:
                if '.' in name:
                    parts = name.rsplit('.', 1)
                    name = parts[0]
                    ext = parts[1]
                name = re.sub(r'[.,_\-]', ' ', name)
                name = re.sub(r'\s+', ' ', name).strip()
            
            list_item = xbmcgui.ListItem(label=name)
            info = {'title': name, 'plot': item['description'], 'size': item['size'], 'mediatype': 'video'}
            name_lower = item['name'].lower()
            res = '480'
            if '2160p' in name_lower or '4k' in name_lower:
                res = '2160'
            elif '1080p' in name_lower:
                res = '1080'
            elif '720p' in name_lower or 'hd' in name_lower:
                res = '720'
            elif '480p' in name_lower:
                res = '480'
            
            audio_info = []
            if 'cz' in name_lower or 'dabing' in name_lower:
                audio_info.append('CZ')
            if 'en' in name_lower or 'english' in name_lower:
                audio_info.append('EN')
            if 'sk' in name_lower or 'slovensky' in name_lower:
                audio_info.append('SK')
            
            if audio_info:
                info['plot'] = f"[COLOR orange][{', '.join(audio_info)}][/COLOR] " + info['plot']
            
            info['plot'] += f"\n\n[B]{ADDON.getLocalizedString(30059)}:[/B] {size_str}"
            if ext:
                info['plot'] += f"\n[B]{ADDON.getLocalizedString(30089)}:[/B] {ext.upper()}"
            info['plot'] += f"\n[B]{ADDON.getLocalizedString(30060)}:[/B] {res}p"
            
            info_tag = list_item.getVideoInfoTag()
            info_tag.setTitle(name)
            info_tag.setPlot(info['plot'])
            info_tag.setMediaType('video')
            
            video_stream = xbmc.VideoStreamDetail()
            video_stream.setWidth(int(res) * 16 // 9)
            video_stream.setHeight(int(res))
            if 'h265' in name_lower or 'hevc' in name_lower or 'x265' in name_lower:
                video_stream.setCodec('hevc')
            elif 'h264' in name_lower or 'x264' in name_lower:
                video_stream.setCodec('h264')
            info_tag.addVideoStream(video_stream)
            
            if item.get('img'):
                list_item.setArt({'thumb': item['img'], 'icon': item['img'], 'poster': item['img']})
            
            list_item.setProperty('IsPlayable', 'true')
            xbmcplugin.addDirectoryItem(HANDLE, url, list_item, isFolder=False)
        
        if HANDLE >= 0:
            xbmcplugin.endOfDirectory(HANDLE)

def _matches_season_episode(file_name, target_season, target_episode):
    if not file_name or target_season is None or target_episode is None:
        return False
    if target_season >= 100:
        return False
    fn = str(file_name).lower()
    patterns = [
        rf'\bs0*{target_season}\s*e0*{target_episode}\b',
        rf'\b0*{target_season}x0*{target_episode}\b',
        rf'\b(?:série|serie|season)\s*0*{target_season}\s*(?:epizoda|díl|dil|ep|e)?\s*0*{target_episode}\b'
    ]
    return any(re.search(p, fn, re.IGNORECASE) for p in patterns)

def play(ident, query=None, title=None, is_autoplay=False):
    current_ident = ident
    current_query = query
    current_title = title
    autoplay_loop = is_autoplay

    while current_ident:
        link = webshare.get_link(current_ident)
        if link:
            item_title = current_title or current_query or "StreamContinuum"
            list_item = xbmcgui.ListItem(label=item_title, path=link)
            info_tag = list_item.getVideoInfoTag()
            info_tag.setTitle(item_title)
            info_tag.setMediaType('video')

            if current_query:
                import history
                history.add_to_history(current_query)
                
            player = xbmc.Player()
            monitor = xbmc.Monitor()

            resolved = False
            if HANDLE >= 0 and not autoplay_loop:
                try:
                    xbmcplugin.setResolvedUrl(HANDLE, True, list_item)
                    resolved = True
                except Exception as e:
                    xbmc.log(f"StreamContinuum: setResolvedUrl error: {e}", xbmc.LOGWARNING)

            if not resolved:
                if player.isPlayingVideo():
                    player.stop()
                    xbmc.sleep(300)

                player.play(link, list_item)

            for _ in range(50):
                if player.isPlayingVideo() or monitor.abortRequested():
                    break
                xbmc.sleep(100)

            # Vyčistit zbývající položky z video playlistu, aby Kodi po dohrání
            # nezačalo automaticky přehrávat alternativní streamy ze seznamu výsledků hledání
            if player.isPlayingVideo():
                try:
                    xbmc.PlayList(xbmc.PLAYLIST_VIDEO).clear()
                except Exception as e:
                    xbmc.log(f"StreamContinuum: Error clearing video playlist on start: {e}", xbmc.LOGDEBUG)

            total_time = 0
            last_pos = 0
            while not monitor.abortRequested() and player.isPlayingVideo():
                try:
                    t = player.getTotalTime()
                    p = player.getTime()
                    if t > 0:
                        total_time = t
                        last_pos = p
                except Exception:
                    pass
                xbmc.sleep(500)

            for _ in range(10):
                if not player.isPlayingVideo():
                    break
                xbmc.sleep(100)
            xbmc.sleep(400)

            try:
                xbmc.PlayList(xbmc.PLAYLIST_VIDEO).clear()
            except Exception:
                pass

            played_to_end = False
            if total_time > 0 and (last_pos / total_time) >= 0.85:
                played_to_end = True
            xbmc.log(
                f"StreamContinuum Play: Playback finished for '{current_query}' "
                f"(played_to_end={played_to_end}, pos={int(last_pos)}/{int(total_time)}s)",
                xbmc.LOGINFO
            )

            if played_to_end and current_query:
                import history
                history.set_watched_status(current_query, True)
                if _is_trakt_enabled():
                    hist_item = history.get_history_item(current_query)
                    if hist_item and hist_item.get('tmdb_id'):
                        tmdb_id = hist_item.get('tmdb_id')
                        is_show = hist_item.get('media_type') in ('tvshow', 'tv', 'show') or history.is_series(current_query)
                        m_type = 'show' if is_show else 'movie'
                        t_id = trakt.get_trakt_id_from_tmdb_id(tmdb_id, m_type)
                        if t_id:
                            trakt.mark_watched(m_type, t_id)
                try:
                    history.check_and_update_next_episodes(force=True)
                except Exception:
                    pass

            next_ep_data = None
            canceled_next_ep_info = None
            autoplay_enabled = ADDON.getSettingBool('autoplay_next')
            if played_to_end and autoplay_enabled and current_query and not monitor.abortRequested():
                import history
                hist_item = history.get_history_item(current_query)
                media_type = hist_item.get('media_type') if hist_item else None
                ws_base, s_num, e_num, ep_code = history.parse_episode_info(current_query)
                is_series_media = (media_type in ('tvshow', 'tv', 'show')) or (s_num is not None and e_num is not None) or history.is_series(current_query)

                if is_series_media and s_num is not None and e_num is not None:
                    season = s_num
                    episode = e_num
                    target_season = season
                    target_episode = episode + 1
                    ws_base = ws_base if ws_base else history.get_base_name(current_query)

                    clean_tmdb_id = hist_item.get('tmdb_id') if hist_item else None
                    try:
                        clean_tmdb_id = int(clean_tmdb_id) if (clean_tmdb_id and str(clean_tmdb_id).strip().lower() not in ('none', '', '0')) else None
                    except (ValueError, TypeError):
                        clean_tmdb_id = None

                    if not clean_tmdb_id and tmdb_module:
                        search_candidates = []
                        if ws_base:
                            search_candidates.append(ws_base)
                        hist_title = hist_item.get('title') if hist_item else None
                        if hist_title and hist_title not in search_candidates:
                            search_candidates.append(hist_title)
                        for s_query in search_candidates:
                            try:
                                search_res = tmdb_module.search_tmdb(s_query)
                                for s_item in search_res:
                                    if s_item.get('type') == 'show' and s_item.get('id'):
                                        clean_tmdb_id = int(s_item.get('id'))
                                        break
                            except Exception:
                                pass
                            if clean_tmdb_id:
                                break

                    next_ep_info = history.resolve_next_episode(
                        clean_tmdb_id,
                        season,
                        episode,
                        tmdb_mod=tmdb_module
                    )
                    next_ep_status = next_ep_info.get('status', 'unknown')
                    target_season = next_ep_info.get('season', target_season)
                    target_episode = next_ep_info.get('episode', target_episode)
                    next_ep_air_date = next_ep_info.get('air_date')
                    has_next_ep = next_ep_status in ('aired', 'unknown')
                    xbmc.log(
                        f"StreamContinuum Play: Next episode resolved for '{current_query}' "
                        f"(tmdb_id={clean_tmdb_id}): status={next_ep_status}, "
                        f"target=S{target_season:02d}E{target_episode:02d}, air_date={next_ep_air_date}",
                        xbmc.LOGINFO
                    )

                    next_ep_query = f"{ws_base} S{target_season:02d}E{target_episode:02d}"

                    if has_next_ep:
                        canceled_next_ep_info = (next_ep_query, ws_base, target_season, target_episode, clean_tmdb_id, hist_item)
                        dialog = xbmcgui.DialogProgress()
                        dialog.create(ADDON.getLocalizedString(30022), f"{ADDON.getLocalizedString(30068)}: {next_ep_query}")
                        matched_results = []
                        search_canceled = False
                        try:
                            dialog.update(0, f"{ADDON.getLocalizedString(30068)}: {next_ep_query}\nVyhledávání na Webshare...")
                            results = webshare.search(next_ep_query)
                            if dialog.iscanceled() or monitor.abortRequested():
                                search_canceled = True
                            elif results:
                                matched_results = [r for r in results if _matches_season_episode(r.get('name', ''), target_season, target_episode)]
                        finally:
                            try:
                                dialog.close()
                            except Exception:
                                pass

                        if not search_canceled and not monitor.abortRequested():
                            if matched_results:
                                selected_item = matched_results[0]
                                item_name = selected_item.get('name', next_ep_query)

                                try:
                                    cnt_val = ADDON.getSetting('autoplay_countdown')
                                    seconds = int(cnt_val) if cnt_val != '' else 10
                                except (ValueError, TypeError):
                                    seconds = 10
                                seconds = max(0, min(seconds, 120))
                                show_continue_btn = ADDON.getSettingBool('autoplay_continue_btn')

                                import autoplay_dialog
                                should_play = autoplay_dialog.run_autoplay_countdown(
                                    heading=ADDON.getLocalizedString(30022),
                                    line1=f"{ADDON.getLocalizedString(30068)}: {next_ep_query}",
                                    line2=item_name,
                                    seconds=seconds,
                                    show_continue_btn=show_continue_btn
                                )

                                if should_play and not monitor.abortRequested():
                                    next_ep_data = (selected_item["ident"], next_ep_query, item_name)
                            else:
                                xbmcgui.Dialog().notification("StreamContinuum", "Automaticky se nepovedlo vybrat správný díl, zkuste to ručně.", xbmcgui.NOTIFICATION_WARNING, 4000)
                                xbmc.sleep(300)
                                xb_next_url = _build_search_url(next_ep_query, tmdb_id=clean_tmdb_id, media_type='tv')
                                xbmc.executebuiltin(f'Container.Update({xb_next_url},replace)')
                                return
                    elif next_ep_status == 'unreleased':
                        ep_code_label = f"S{target_season:02d}E{target_episode:02d}"
                        if next_ep_air_date:
                            formatted_air_date = next_ep_air_date.strftime('%d.%m.%Y')
                            unreleased_msg = ADDON.getLocalizedString(30197).format(ep_code_label, formatted_air_date)
                        else:
                            unreleased_msg = ADDON.getLocalizedString(30198).format(ep_code_label)
                        xbmcgui.Dialog().notification("StreamContinuum", unreleased_msg, xbmcgui.NOTIFICATION_INFO, 6000)
                elif not is_series_media:
                    # Přehrávání filmů: Autoplay je povolen POUZE pro vícedílné filmy (CD1/CD2, Část 1/2...)
                    # a to jedině tehdy, pokud má uživatel zapnutou explicitní volbu v nastavení.
                    allow_multipart = ADDON.getSettingBool('autoplay_multipart_movies')
                    if allow_multipart:
                        curr_part, next_part, next_part_query = history.get_next_movie_part_query(current_query, current_title)
                        if curr_part and next_part and next_part_query:
                            dialog = xbmcgui.DialogProgress()
                            dialog.create(ADDON.getLocalizedString(30022), f"{ADDON.getLocalizedString(30068)}: {next_part_query}")
                            matched_results = []
                            search_canceled = False
                            try:
                                dialog.update(0, f"{ADDON.getLocalizedString(30068)}: {next_part_query}\nVyhledávání na Webshare...")
                                results = webshare.search(next_part_query)
                                if dialog.iscanceled() or monitor.abortRequested():
                                    search_canceled = True
                                elif results:
                                    matched_results = [r for r in results if history.matches_movie_part(r.get('name', ''), next_part)]
                            finally:
                                try:
                                    dialog.close()
                                except Exception:
                                    pass

                            if not search_canceled and not monitor.abortRequested() and matched_results:
                                selected_item = matched_results[0]
                                item_name = selected_item.get('name', next_part_query)

                                try:
                                    cnt_val = ADDON.getSetting('autoplay_countdown')
                                    seconds = int(cnt_val) if cnt_val != '' else 10
                                except (ValueError, TypeError):
                                    seconds = 10
                                seconds = max(0, min(seconds, 120))
                                show_continue_btn = ADDON.getSettingBool('autoplay_continue_btn')

                                import autoplay_dialog
                                should_play = autoplay_dialog.run_autoplay_countdown(
                                    heading=ADDON.getLocalizedString(30022),
                                    line1=f"{ADDON.getLocalizedString(30068)}: {next_part_query}",
                                    line2=item_name,
                                    seconds=seconds,
                                    show_continue_btn=show_continue_btn
                                )

                                if should_play and not monitor.abortRequested():
                                    next_ep_data = (selected_item["ident"], next_part_query, item_name)

            if next_ep_data:
                current_ident, current_query, current_title = next_ep_data
                autoplay_loop = True
            else:
                if played_to_end and canceled_next_ep_info:
                    try:
                        import history
                        c_next_query, c_ws_base, c_ts, c_te, c_tid, c_hist = canceled_next_ep_info
                        wl_now = [it for it in history.get_history(deduplicate=True) if not it.get('is_watched', True)]
                        has_wl_for_show = False
                        for cand in wl_now:
                            cand_wb, _, _, _ = history.parse_episode_info(cand.get('query', ''))
                            if c_ws_base and cand_wb and history.normalize_match_key(c_ws_base) == history.normalize_match_key(cand_wb):
                                has_wl_for_show = True
                                break
                            if c_tid and cand.get('tmdb_id') and str(cand.get('tmdb_id')) == str(c_tid):
                                has_wl_for_show = True
                                break
                        if not has_wl_for_show:
                            fallback_meta = {
                                'tmdb_id': c_tid,
                                'media_type': 'tvshow',
                                'title': (c_hist.get('title') if c_hist else None) or c_ws_base,
                                'year': c_hist.get('year') if c_hist else None,
                                'plot': (c_hist.get('plot') if c_hist else '') or '',
                                'genres': (c_hist.get('genres') if c_hist else []) or [],
                                'rating': c_hist.get('rating') if c_hist else None,
                                'runtime': c_hist.get('runtime') if c_hist else None,
                                'poster': c_hist.get('poster') if c_hist else None,
                                'fanart': c_hist.get('fanart') if c_hist else None,
                                'still': None,
                            }
                            if c_tid and tmdb_module:
                                try:
                                    s_eps = tmdb_module.get_season_episodes(c_tid, c_ts) or []
                                    ep_obj = next((ep for ep in s_eps if ep.get('episode_number') == c_te), None)
                                    if ep_obj:
                                        if ep_obj.get('overview'):
                                            fallback_meta['plot'] = ep_obj.get('overview')
                                        if ep_obj.get('still'):
                                            fallback_meta['still'] = ep_obj.get('still')
                                        if ep_obj.get('runtime'):
                                            fallback_meta['runtime'] = ep_obj.get('runtime')
                                except Exception:
                                    pass
                            history.add_to_watchlist_local(c_next_query, fallback_meta)
                    except Exception as e:
                        xbmc.log(f"StreamContinuum: Fallback watchlist insert after canceled autoplay failed: {e}", xbmc.LOGWARNING)

                after = ADDON.getSetting('after_playback')
                safe_query = urllib.parse.quote_plus(current_query) if current_query else ""
                open_detail = ADDON.getSettingBool('open_last_history')
                target_wl_query = None
                if after == '5' and open_detail:
                    try:
                        import history
                        wl_items = [it for it in history.get_history(deduplicate=True) if not it.get('is_watched', True)]
                        if current_query:
                            wb, s, e, _ = history.parse_episode_info(current_query)
                            for cand in wl_items:
                                c_wb, c_s, c_e, _ = history.parse_episode_info(cand.get('query', ''))
                                if wb and c_wb and history.normalize_match_key(wb) == history.normalize_match_key(c_wb):
                                    target_wl_query = cand.get('query')
                                    break
                            if not target_wl_query:
                                # Fallback podle TMDb ID
                                hist_it = history.get_history_item(current_query)
                                c_tid = hist_it.get('tmdb_id') if hist_it else None
                                if c_tid:
                                    for cand in wl_items:
                                        cand_tid = cand.get('tmdb_id')
                                        if cand_tid and str(cand_tid) == str(c_tid):
                                            target_wl_query = cand.get('query')
                                            break
                    except Exception:
                        target_wl_query = None

                try:
                    import sync
                    sync.sync_history_bg(silent=True, force=True, reason="after_playback")
                except Exception:
                    pass

                xbmc.sleep(400)
                ts_now = int(time.time())
                xbmc.log(
                    f"StreamContinuum Play: Executing post-playback action after='{after}', "
                    f"open_detail={open_detail}, target_wl_query='{target_wl_query}'",
                    xbmc.LOGINFO
                )

                if after == '0' and current_query:
                    xbmc.executebuiltin(f'Container.Update({sys.argv[0]}?action=search&query={safe_query},replace)')
                elif after == '1':
                    xbmc.executebuiltin(f'Container.Update({sys.argv[0]}?action=search,replace)')
                elif after == '3':
                    if open_detail and current_query:
                        xbmc.executebuiltin(f'Container.Update({sys.argv[0]}?action=history_menu&query={safe_query}&source=history&show_full=1,replace)')
                    else:
                        xbmc.executebuiltin(f'Container.Update({sys.argv[0]}?action=history&_t={ts_now},replace)')
                elif after == '4' and current_query:
                    xbmc.executebuiltin(f'RunPlugin({sys.argv[0]}?action=search_prefill&query={safe_query})')
                elif after == '5':
                    if open_detail:
                        if target_wl_query:
                            safe_wl_query = urllib.parse.quote_plus(target_wl_query)
                            xbmc.executebuiltin(f'Container.Update({sys.argv[0]}?action=history_menu&query={safe_wl_query}&source=watchlist&show_full=1,replace)')
                        elif current_query:
                            # Fallback do detailu v historii pro právě zhlédnutou položku
                            xbmc.executebuiltin(f'Container.Update({sys.argv[0]}?action=history_menu&query={safe_query}&source=history&show_full=1,replace)')
                        else:
                            xbmc.executebuiltin(f'Container.Update({sys.argv[0]}?action=watchlist&_t={ts_now},replace)')
                    else:
                        xbmc.executebuiltin(f'Container.Update({sys.argv[0]}?action=watchlist&_t={ts_now},replace)')
                xbmc.log("StreamContinuum Play: Exiting play() loop cleanly.", xbmc.LOGINFO)
                break
        else:
            # Ověření, zda selhání nebylo způsobeno vypršeným VIP členstvím
            is_vip_active = ADDON.getSettingBool('ws_vip_is_active')
            vip_days_num = 0
            try:
                vip_days_num = int(ADDON.getSetting('ws_vip_days_num') or '0')
            except (ValueError, TypeError):
                pass

            if not is_vip_active or vip_days_num <= 0:
                try:
                    vinfo = webshare.check_vip_status(force_refresh=True)
                    if not vinfo.get('vip'):
                        xbmcgui.Dialog().notification("StreamContinuum", ADDON.getLocalizedString(30179), xbmcgui.NOTIFICATION_ERROR, 5000)
                    else:
                        xbmcgui.Dialog().notification("StreamContinuum", ADDON.getLocalizedString(30061), xbmcgui.NOTIFICATION_ERROR, 3000)
                except Exception:
                    xbmcgui.Dialog().notification("StreamContinuum", ADDON.getLocalizedString(30179), xbmcgui.NOTIFICATION_ERROR, 5000)
            else:
                xbmcgui.Dialog().notification("StreamContinuum", ADDON.getLocalizedString(30061), xbmcgui.NOTIFICATION_ERROR, 3000)
            break

def show_watchlist():
    import history
    try:
        history.check_and_update_next_episodes()
    except Exception as e:
        xbmc.log(f"StreamContinuum: Watchlist auto-sync next episodes error: {e}", xbmc.LOGWARNING)

    all_items = history.get_history(deduplicate=True)
    items = [item for item in all_items if not item.get('is_watched', True)]
    # Řazení watchlistu podle času přidání / aktualizace sestupně
    items.sort(
        key=lambda x: max(
            history._safe_timestamp(x.get('updated_at')),
            history._safe_timestamp(x.get('added_at'))
        ),
        reverse=True
    )
    
    xbmcplugin.setPluginCategory(HANDLE, ADDON.getLocalizedString(30051))
    xbmcplugin.setContent(HANDLE, 'videos')
    xbmcplugin.addSortMethod(HANDLE, xbmcplugin.SORT_METHOD_UNSORTED)

    if not items:
        xbmcgui.Dialog().notification("StreamContinuum", ADDON.getLocalizedString(30074), xbmcgui.NOTIFICATION_INFO, 3000)
        
    items_meta_updated = False
    for item in items:
        query = item.get('query', '')
        raw_title = item.get('title')
        year = item.get('year')
        plot = item.get('plot') or ''
        genres = item.get('genres', [])
        rating = item.get('rating')
        runtime = item.get('runtime')
        poster = item.get('poster')
        fanart = item.get('fanart')
        is_tv = item.get('media_type') in ('tvshow', 'tv', 'show') or history.is_series(query)
        ep_match = re.search(r'\b(?:S(\d+)\s*E(\d+)|\b([0-9]{1,2})x([0-9]{1,3})\b)', query, re.IGNORECASE)
        s_num = None
        e_num = None
        ep_suffix = ""
        if ep_match:
            s_num = int(ep_match.group(1) or ep_match.group(3))
            e_num = int(ep_match.group(2) or ep_match.group(4))
            ep_suffix = f" S{s_num:02d}E{e_num:02d}"

        if ep_match:
            media_type = 'episode'
        elif is_tv:
            media_type = 'tvshow'
        else:
            media_type = 'movie'

        # Pokud u položky chybí délka (runtime), zkusit ji spolehlivě dohledat z TMDb
        if (runtime is None or runtime == 0) and item.get('tmdb_id') and tmdb_module:
            try:
                t_id = item.get('tmdb_id')
                if media_type in ('tvshow', 'episode'):
                    s_details = tmdb_module.get_show_seasons(t_id)
                    if s_details and s_details.get('runtime'):
                        runtime = s_details.get('runtime')
                        item['runtime'] = runtime
                        items_meta_updated = True
                    else:
                        item['runtime'] = -1
                        items_meta_updated = True
                else:
                    m_details = tmdb_module.get_movie_details(t_id) if hasattr(tmdb_module, 'get_movie_details') else None
                    if m_details and m_details.get('runtime'):
                        runtime = m_details.get('runtime')
                        item['runtime'] = runtime
                        items_meta_updated = True
                    else:
                        item['runtime'] = -1
                        items_meta_updated = True
            except Exception:
                pass

        rating_raw = float(rating) if rating else 0
        rating_percent = int(rating_raw * 10) if rating_raw > 0 else 0
        r_prefix = f"[{rating_percent}%] " if rating_percent > 0 else ""

        if raw_title and not history.has_non_latin(raw_title):
            base_display = history.sanitize_title(raw_title)
            label = f"{r_prefix}{base_display} ({year}){ep_suffix}" if year else f"{r_prefix}{base_display}{ep_suffix}"
        else:
            base_name = history.get_base_name(query)
            label = f"{r_prefix}{base_name}{ep_suffix}" if ep_suffix else f"{r_prefix}{base_name or query}"

        still = item.get('still')
        list_item = _make_media_list_item(
            label=label, year=year, plot=plot, genres_str=', '.join(genres) if genres else '',
            rating=rating, runtime_min=runtime if (runtime and int(runtime) > 0) else None, poster=still if still else poster, fanart=fanart if fanart else get_asset('fa-watchlist.jpg'), media_type=media_type,
            is_watched=False
        )
        art_dict = {}
        if still:
            art_dict['still'] = still
            art_dict['thumb'] = still
            art_dict['icon'] = still
            if media_type != 'episode':
                art_dict['poster'] = poster or still
        elif poster:
            art_dict['poster'] = poster
            art_dict['thumb'] = poster
        if poster:
            art_dict['season.poster'] = poster
            art_dict['tvshow.poster'] = poster
        if fanart:
            art_dict['fanart'] = fanart
        if art_dict:
            list_item.setArt(art_dict)
        if ep_match:
            info_tag = list_item.getVideoInfoTag()
            if s_num is not None:
                info_tag.setSeason(s_num)
            if e_num is not None:
                info_tag.setEpisode(e_num)
        
        cm = [
            (ADDON.getLocalizedString(30072), f'RunPlugin({sys.argv[0]}?action=history_mark&query={urllib.parse.quote_plus(query)}&watched=1&source=watchlist)'),
            (ADDON.getLocalizedString(30134), f'RunPlugin({sys.argv[0]}?action=watchlist_remove&query={urllib.parse.quote_plus(query)})'),
            (ADDON.getLocalizedString(30187), f'RunPlugin({sys.argv[0]}?action=watchlist_refresh)'),
            (ADDON.getLocalizedString(30120), f'Container.Update({sys.argv[0]}?action=history_tmdb_identify_search&original_query={urllib.parse.quote_plus(query)})'),
            (ADDON.getLocalizedString(30065), f'RunPlugin({sys.argv[0]}?action=history_edit&query={urllib.parse.quote_plus(query)})'),
        ]
        list_item.addContextMenuItems(cm)
        
        url = f"{sys.argv[0]}?action=history_menu&query={urllib.parse.quote_plus(query)}&source=watchlist"
        xbmcplugin.addDirectoryItem(HANDLE, url, list_item, isFolder=True)

    cat_label = f"[COLOR #01b4e4]+ {ADDON.getLocalizedString(30130)}[/COLOR]"
    cat_item = xbmcgui.ListItem(label=cat_label)
    cat_item.setArt({'icon': 'DefaultAddonVideo.png', 'thumb': 'DefaultAddonVideo.png', 'fanart': get_asset('fa-watchlist.jpg')})
    cat_url = f"{sys.argv[0]}?action=tmdb_menu"
    xbmcplugin.addDirectoryItem(HANDLE, cat_url, cat_item, isFolder=True)

    refresh_label = f"[COLOR #01b4e4]• {ADDON.getLocalizedString(30187)}[/COLOR]"
    refresh_item = xbmcgui.ListItem(label=refresh_label)
    refresh_item.setArt({'icon': 'DefaultAddonService.png', 'thumb': 'DefaultAddonService.png', 'fanart': get_asset('fa-watchlist.jpg')})
    refresh_url = f"{sys.argv[0]}?action=watchlist_refresh"
    xbmcplugin.addDirectoryItem(HANDLE, refresh_url, refresh_item, isFolder=False)
        
    if items_meta_updated:
        try:
            history._save_history(all_items)
        except Exception:
            pass

    xbmcplugin.endOfDirectory(HANDLE, succeeded=True, updateListing=False, cacheToDisc=False)

def show_history(force_list=False):
    import history
    all_items = history.get_history(deduplicate=not force_list)
    items = [item for item in all_items if item.get('is_watched', True)]
    # Řazení historie podle data shlédnutí poslední epizody / díla sestupně
    items.sort(
        key=lambda x: (
            history._safe_timestamp(x.get('last_played_at')) or history._safe_timestamp(x.get('added_at'))
        ),
        reverse=True
    )
    
    if not items:
        xbmcgui.Dialog().notification("StreamContinuum", ADDON.getLocalizedString(30062), xbmcgui.NOTIFICATION_INFO, 3000)
        if HANDLE >= 0:
            xbmcplugin.endOfDirectory(HANDLE, succeeded=True, updateListing=False, cacheToDisc=False)
        return

    xbmcplugin.setPluginCategory(HANDLE, ADDON.getLocalizedString(30053))
    xbmcplugin.setContent(HANDLE, 'videos')
    xbmcplugin.addSortMethod(HANDLE, xbmcplugin.SORT_METHOD_UNSORTED)
        
    for item in items:
        query = item.get('query', '')
        raw_title = item.get('title')
        year = item.get('year')
        plot = item.get('plot') or ''
        genres = item.get('genres', [])
        rating = item.get('rating')
        runtime = item.get('runtime')
        poster = item.get('poster')
        fanart = item.get('fanart')
        is_watched = bool(item.get('is_watched', True))
        is_tv = item.get('media_type') in ('tvshow', 'tv', 'show') or history.is_series(query)
        
        ep_match = re.search(r'\b(?:S(\d+)\s*E(\d+)|\b([0-9]{1,2})x([0-9]{1,3})\b)', query, re.IGNORECASE)
        s_num = None
        e_num = None
        ep_suffix = ""
        if ep_match:
            s_num = int(ep_match.group(1) or ep_match.group(3))
            e_num = int(ep_match.group(2) or ep_match.group(4))
            ep_suffix = f" S{s_num:02d}E{e_num:02d}"

        if ep_match:
            media_type = 'episode'
        elif is_tv:
            media_type = 'tvshow'
        else:
            media_type = 'movie'

        rating_raw = float(rating) if rating else 0
        rating_percent = int(rating_raw * 10) if rating_raw > 0 else 0
        r_prefix = f"[{rating_percent}%] " if rating_percent > 0 else ""

        if raw_title and not history.has_non_latin(raw_title):
            base_display = history.sanitize_title(raw_title)
            if year:
                label = f"{r_prefix}{base_display} ({year}){ep_suffix}"
            else:
                label = f"{r_prefix}{base_display}{ep_suffix}"
        else:
            base_name = history.get_base_name(query)
            if ep_suffix:
                label = f"{r_prefix}{base_name}{ep_suffix}"
            else:
                label = f"{r_prefix}{base_name or query}"

        still = item.get('still')
        list_item = _make_media_list_item(
            label=label, year=year, plot=plot, genres_str=', '.join(genres) if genres else '',
            rating=rating, runtime_min=runtime, poster=still if still else poster, fanart=fanart, media_type=media_type,
            is_watched=is_watched
        )
        art_dict = {}
        if still:
            art_dict['still'] = still
            art_dict['thumb'] = still
            art_dict['icon'] = still
            if media_type != 'episode':
                art_dict['poster'] = poster or still
        elif poster:
            art_dict['poster'] = poster
            art_dict['thumb'] = poster
        if poster:
            art_dict['season.poster'] = poster
            art_dict['tvshow.poster'] = poster
        if fanart:
            art_dict['fanart'] = fanart
        if art_dict:
            list_item.setArt(art_dict)
        if ep_match:
            info_tag = list_item.getVideoInfoTag()
            if s_num is not None:
                info_tag.setSeason(s_num)
            if e_num is not None:
                info_tag.setEpisode(e_num)
        
        cm = []
        if not is_watched:
            cm.append((ADDON.getLocalizedString(30072), f'RunPlugin({sys.argv[0]}?action=history_mark&query={urllib.parse.quote_plus(query)}&watched=1)'))
        else:
            cm.append((ADDON.getLocalizedString(30073), f'RunPlugin({sys.argv[0]}?action=history_mark&query={urllib.parse.quote_plus(query)}&watched=0)'))

        if is_tv:
            cm.append((ADDON.getLocalizedString(30133), f'RunPlugin({sys.argv[0]}?action=watchlist_add_from_history&query={urllib.parse.quote_plus(query)})'))

        cm.extend([
            (ADDON.getLocalizedString(30120), f'Container.Update({sys.argv[0]}?action=history_tmdb_identify_search&original_query={urllib.parse.quote_plus(query)})'),
            (ADDON.getLocalizedString(30065), f'RunPlugin({sys.argv[0]}?action=history_edit&query={urllib.parse.quote_plus(query)})'),
            (ADDON.getLocalizedString(30066), f'RunPlugin({sys.argv[0]}?action=history_delete&query={urllib.parse.quote_plus(query)})'),
        ])
        list_item.addContextMenuItems(cm)
        
        url = f"{sys.argv[0]}?action=history_menu&query={urllib.parse.quote_plus(query)}"
        xbmcplugin.addDirectoryItem(HANDLE, url, list_item, isFolder=True)
        
    xbmcplugin.endOfDirectory(HANDLE, succeeded=True, updateListing=False, cacheToDisc=False)

def history_menu(query, title=None, show_full_history_link=False, source=None):
    if not query:
        xbmcgui.Dialog().notification("StreamContinuum", ADDON.getLocalizedString(30062), xbmcgui.NOTIFICATION_INFO, 3000)
        if HANDLE >= 0:
            xbmcplugin.endOfDirectory(HANDLE, succeeded=False)
        return
    import history
    hist_item = history.get_history_item(query)
    raw_title = (hist_item.get('title') if hist_item else None) or title
    if raw_title and history.has_non_latin(raw_title):
        raw_title = None
    year = hist_item.get('year') if hist_item else None
    plot = (hist_item.get('plot') if hist_item else '') or ''
    genres = hist_item.get('genres', []) if hist_item else []
    rating = hist_item.get('rating') if hist_item else None
    runtime = hist_item.get('runtime') if hist_item else None
    poster = hist_item.get('poster') if hist_item and hist_item.get('poster') else None
    default_fa = get_asset('fa-watchlist.jpg') if source == 'watchlist' else get_asset('fa-history.png')
    fanart = hist_item.get('fanart') if hist_item and hist_item.get('fanart') else default_fa
    is_watched = bool(hist_item.get('is_watched', True)) if hist_item else True
    tmdb_id = hist_item.get('tmdb_id') if hist_item else None
    clean_tmdb_id = tmdb_id if (tmdb_id and str(tmdb_id).strip().lower() != 'none') else None
    is_tv = (hist_item.get('media_type') in ('tvshow', 'tv', 'show') if hist_item else False) or history.is_series(query)
    media_type = 'tvshow' if is_tv else 'movie'

    display_title = history.sanitize_title(raw_title) or history.get_base_name(query) or query
    cat_prefix = ADDON.getLocalizedString(30051) if source == 'watchlist' else ADDON.getLocalizedString(30064)
    xbmcplugin.setPluginCategory(HANDLE, f"{cat_prefix}: {display_title}")
    xbmcplugin.setContent(HANDLE, 'episodes' if is_tv else 'videos')
    trakt_token = ADDON.getSetting('trakt_token')
    enable_trakt_menu = ADDON.getSettingBool('enable_trakt_menu')

    items = []
    if show_full_history_link or source == 'watchlist':
        if source == 'watchlist':
            items.append({
                'label': f"[COLOR #e50914]{ADDON.getLocalizedString(30051)}[/COLOR]",
                'action': 'watchlist_list_replace',
                'icon': 'DefaultFolder.png',
                'thumb': 'DefaultFolder.png',
                'poster': None,
                'fanart': fanart,
                'plot': '',
                'is_utility': True,
                'is_folder': False
            })
        elif show_full_history_link:
            items.append({
                'label': f"[COLOR #cc9900]{ADDON.getLocalizedString(30131)}[/COLOR]",
                'action': 'history_list_replace',
                'icon': 'DefaultFolder.png',
                'thumb': 'DefaultFolder.png',
                'poster': None,
                'fanart': fanart,
                'plot': '',
                'is_utility': True,
                'is_folder': False
            })

    ep_match = re.search(r'^(.*?)(?:[\s._-]+)?(?:S(\d+)\s*E(\d+)|\b([0-9]{1,2})x([0-9]{1,3})\b)', query, re.IGNORECASE)
    season = None
    episode = None
    ws_base = None
    if ep_match:
        raw_base = ep_match.group(1).strip() if ep_match.group(1) else ""
        cleaned_base = re.sub(r'[\s._-]+$', '', raw_base).strip()
        season = int(ep_match.group(2) or ep_match.group(4))
        episode = int(ep_match.group(3) or ep_match.group(5))
        ws_base = cleaned_base if cleaned_base else history.get_base_name(query)
    else:
        ws_base = history.get_base_name(query) if is_tv else None

    if is_tv and clean_tmdb_id is None and tmdb_module:
        try:
            search_title = raw_title or ws_base or display_title
            if search_title:
                search_res = tmdb_module.search_tmdb(search_title)
                for s_item in search_res:
                    if s_item.get('type') == 'show' and s_item.get('id'):
                        clean_tmdb_id = s_item.get('id')
                        break
        except Exception as e:
            xbmc.log(f"StreamContinuum: Auto TMDb lookup error in history_menu: {e}", xbmc.LOGWARNING)

    cached_episodes_curr = []
    cached_episodes_next = []
    cached_episodes_prev = []
    seasons_meta = []
    today = datetime.date.today()

    if clean_tmdb_id and tmdb_module and ep_match:
        try:
            show_details = tmdb_module.get_show_seasons(clean_tmdb_id)
            if show_details and 'seasons' in show_details:
                seasons_meta = show_details.get('seasons', [])
                if not runtime and show_details.get('runtime'):
                    runtime = show_details.get('runtime')
            if season is not None:
                cached_episodes_curr = tmdb_module.get_season_episodes(clean_tmdb_id, season) or []
        except Exception as e:
            xbmc.log(f"StreamContinuum: TMDb fetch error for history_menu: {e}", xbmc.LOGWARNING)

    def _format_ep_info(ep_obj, default_label, prefix=""):
        if not ep_obj:
            help_text = "" if clean_tmdb_id else f"\n\n[COLOR #01b4e4]{ADDON.getLocalizedString(30120)}[/COLOR]"
            return default_label, None, plot + help_text, year, rating, runtime
        ep_n = ep_obj.get('episode_number', 0)
        ep_s = ep_obj.get('season_number', season)
        ep_t = ep_obj.get('name') or ADDON.getLocalizedString(30108).format(ep_n)
        ep_o = ep_obj.get('overview') or plot
        ep_still = ep_obj.get('still') or None
        ep_r = ep_obj.get('rating') or rating
        ep_rt = ep_obj.get('runtime') or runtime
        air_date = ep_obj.get('air_date', '')
        date_label = ""
        if air_date:
            dt = history._parse_iso_date(air_date)
            if dt is not None:
                formatted_date = dt.strftime('%d.%m.%Y')
                date_label = f" [COLOR red]({formatted_date})[/COLOR]" if dt > today else f" [COLOR gray]({formatted_date})[/COLOR]"
            else:
                date_label = f" [COLOR gray]({str(air_date)[:10]})[/COLOR]"
        r_raw = float(ep_r) if ep_r else 0
        r_pct = int(round(r_raw * 10)) if r_raw > 0 else 0
        r_pfx = f"[{r_pct}%] " if r_pct > 0 else ""
        full_label = f"{r_pfx}{prefix} (S{ep_s:02d}E{ep_n:02d} - {ep_t}){date_label}" if prefix else f"{r_pfx}S{ep_s:02d}E{ep_n:02d} - {ep_t}{date_label}"
        return full_label, ep_still, ep_o, str(air_date)[:4] if air_date else year, ep_r, ep_rt

    extra_search_meta = f"&tmdb_id={clean_tmdb_id}&media_type={'tv' if is_tv else 'movie'}" if clean_tmdb_id else ""
    if ep_match:
        curr_ep_obj = next((e for e in cached_episodes_curr if e.get('episode_number') == episode), None)
        search_lbl, s_still, s_plot, s_year, s_rating, s_runtime = _format_ep_info(curr_ep_obj, f"{ADDON.getLocalizedString(30057)} (S{season:02d}E{episode:02d})", ADDON.getLocalizedString(30057))
        items.append({
            'label': search_lbl,
            'action': f'search&query={urllib.parse.quote_plus(query)}{extra_search_meta}',
            'icon': s_still or poster or 'DefaultAddonsSearch.png',
            'thumb': s_still or poster or 'DefaultAddonsSearch.png',
            'still': s_still,
            'poster': poster,
            'fanart': fanart,
            'plot': s_plot,
            'year': s_year,
            'rating': s_rating,
            'runtime': s_runtime,
            'season': season,
            'episode': episode,
            'is_folder': True
        })
    else:
        items.append({
            'label': ADDON.getLocalizedString(30057),
            'action': f'search&query={urllib.parse.quote_plus(query)}{extra_search_meta}',
            'icon': 'DefaultAddonsSearch.png',
            'thumb': poster or 'DefaultAddonsSearch.png',
            'poster': poster,
            'fanart': fanart,
            'plot': plot if clean_tmdb_id else (plot + f"\n\n[COLOR #01b4e4]{ADDON.getLocalizedString(30120)}[/COLOR]"),
            'year': year,
            'rating': rating,
            'runtime': runtime,
            'is_folder': True
        })

    items.append({
        'label': ADDON.getLocalizedString(30065),
        'action': f'history_edit&query={urllib.parse.quote_plus(query)}',
        'icon': 'DefaultEdit.png',
        'thumb': poster or 'DefaultEdit.png',
        'poster': poster,
        'fanart': fanart,
        'plot': '',
        'is_utility': True,
        'is_folder': False
    })

    if ep_match and ws_base:
        has_next_ep = True
        has_next_season = False
        next_ep_season = season
        next_ep_number = episode + 1
        next_ep_obj = None

        if seasons_meta:
            curr_s_obj = next((s for s in seasons_meta if s.get('season_number') == season), None)
            if curr_s_obj:
                max_eps = curr_s_obj.get('episode_count', 0)
                if max_eps > 0 and episode + 1 > max_eps:
                    # Konec aktuální série - vyhledat první epizodu následující řady
                    higher_seasons = [s for s in seasons_meta if (s.get('season_number') or 0) > season and (s.get('season_number') or 0) > 0]
                    higher_seasons.sort(key=lambda x: x.get('season_number') or 0)
                    if higher_seasons:
                        next_s_obj = higher_seasons[0]
                        next_ep_season = next_s_obj.get('season_number')
                        next_ep_number = 1
                        if clean_tmdb_id and tmdb_module:
                            try:
                                cached_episodes_next = tmdb_module.get_season_episodes(clean_tmdb_id, next_ep_season) or []
                                next_ep_obj = next((e for e in cached_episodes_next if e.get('episode_number') == 1), None) or (cached_episodes_next[0] if cached_episodes_next else None)
                                if next_ep_obj and next_ep_obj.get('episode_number'):
                                    next_ep_number = next_ep_obj.get('episode_number')
                            except Exception:
                                pass
                    else:
                        has_next_ep = False
            has_next_season = any((s.get('season_number') or 0) > season and (s.get('season_number') or 0) > 0 for s in seasons_meta)

        n_lbl = n_still = n_plot = n_yr = n_rt = n_dur = None
        if has_next_ep:
            if next_ep_season == season:
                next_ep_obj = next((e for e in cached_episodes_curr if e.get('episode_number') == next_ep_number), None)
                n_lbl, n_still, n_plot, n_yr, n_rt, n_dur = _format_ep_info(next_ep_obj, f'{ADDON.getLocalizedString(30068)} (E+{next_ep_number:02d})', ADDON.getLocalizedString(30068))
            else:
                n_lbl, n_still, n_plot, n_yr, n_rt, n_dur = _format_ep_info(next_ep_obj, f'{ADDON.getLocalizedString(30068)} (S{next_ep_season:02d}E{next_ep_number:02d})', ADDON.getLocalizedString(30068))
            items.append({
                'label': n_lbl,
                'action': f'search&query={urllib.parse.quote_plus(f"{ws_base} S{next_ep_season:02d}E{next_ep_number:02d}")}{extra_search_meta}',
                'icon': n_still or poster or 'DefaultVideoEpisodes.png',
                'thumb': n_still or poster or 'DefaultVideoEpisodes.png',
                'still': n_still,
                'poster': poster,
                'fanart': fanart,
                'plot': n_plot,
                'year': n_yr,
                'rating': n_rt,
                'runtime': n_dur,
                'season': next_ep_season,
                'episode': next_ep_number,
                'is_folder': True
            })

        p_lbl = p_still = p_plot = p_yr = p_rt = p_dur = None
        if episode > 1:
            prev_ep_obj = next((e for e in cached_episodes_curr if e.get('episode_number') == episode - 1), None)
            p_lbl, p_still, p_plot, p_yr, p_rt, p_dur = _format_ep_info(prev_ep_obj, f'{ADDON.getLocalizedString(30069)} (E-{episode-1:02d})', ADDON.getLocalizedString(30069))
            items.append({
                'label': p_lbl,
                'action': f'search&query={urllib.parse.quote_plus(f"{ws_base} S{season:02d}E{episode-1:02d}")}{extra_search_meta}',
                'icon': p_still or poster or 'DefaultVideoEpisodes.png',
                'thumb': p_still or poster or 'DefaultVideoEpisodes.png',
                'still': p_still,
                'poster': poster,
                'fanart': fanart,
                'plot': p_plot,
                'year': p_yr,
                'rating': p_rt,
                'runtime': p_dur,
                'season': season,
                'episode': episode - 1,
                'is_folder': True
            })

        ns_lbl = ns_still = ns_plot = ns_yr = ns_rt = ns_dur = None
        if has_next_season and next_ep_season == season:
            next_s_first_ep = None
            if clean_tmdb_id and tmdb_module:
                try:
                    if not cached_episodes_next:
                        cached_episodes_next = tmdb_module.get_season_episodes(clean_tmdb_id, season + 1) or []
                    next_s_first_ep = next((e for e in cached_episodes_next if e.get('episode_number') == 1), None)
                except Exception:
                    pass
            ns_lbl, ns_still, ns_plot, ns_yr, ns_rt, ns_dur = _format_ep_info(next_s_first_ep, f'{ADDON.getLocalizedString(30070)} (S{season+1:02d}E01)', ADDON.getLocalizedString(30070))
            items.append({
                'label': ns_lbl,
                'action': f'search&query={urllib.parse.quote_plus(f"{ws_base} S{season+1:02d}E01")}{extra_search_meta}',
                'icon': ns_still or poster or 'DefaultVideoEpisodes.png',
                'thumb': ns_still or poster or 'DefaultVideoEpisodes.png',
                'still': ns_still,
                'poster': poster,
                'fanart': fanart,
                'plot': ns_plot,
                'year': ns_yr,
                'rating': ns_rt,
                'runtime': ns_dur,
                'season': season + 1,
                'episode': 1,
                'is_folder': True
            })

        ps_lbl = ps_still = ps_plot = ps_yr = ps_rt = ps_dur = None
        if season > 1:
            prev_s_first_ep = None
            if clean_tmdb_id and tmdb_module:
                try:
                    cached_episodes_prev = tmdb_module.get_season_episodes(clean_tmdb_id, season - 1) or []
                    prev_s_first_ep = next((e for e in cached_episodes_prev if e.get('episode_number') == 1), None)
                except Exception:
                    pass
            ps_lbl, ps_still, ps_plot, ps_yr, ps_rt, ps_dur = _format_ep_info(prev_s_first_ep, f'{ADDON.getLocalizedString(30071)} (S{season-1:02d}E01)', ADDON.getLocalizedString(30071))
            items.append({
                'label': ps_lbl,
                'action': f'search&query={urllib.parse.quote_plus(f"{ws_base} S{season-1:02d}E01")}{extra_search_meta}',
                'icon': ps_still or poster or 'DefaultVideoEpisodes.png',
                'thumb': ps_still or poster or 'DefaultVideoEpisodes.png',
                'still': ps_still,
                'poster': poster,
                'fanart': fanart,
                'plot': ps_plot,
                'year': ps_yr,
                'rating': ps_rt,
                'runtime': ps_dur,
                'season': season - 1,
                'episode': 1,
                'is_folder': True
            })

    if is_tv:
        items.append({
            'label': ADDON.getLocalizedString(30135),
            'action': f'tmdb_show_seasons&title={urllib.parse.quote_plus(display_title)}&tmdb_id={clean_tmdb_id or ""}&ws_base={urllib.parse.quote_plus(ws_base or "")}',
            'icon': 'DefaultTVShows.png',
            'thumb': poster or 'DefaultTVShows.png',
            'poster': poster,
            'fanart': fanart,
            'plot': plot,
            'is_utility': True,
            'is_folder': True
        })

    if is_tv and source != 'watchlist':
        items.append({
            'label': ADDON.getLocalizedString(30133),
            'action': f'watchlist_add_from_history&query={urllib.parse.quote_plus(query)}',
            'icon': 'DefaultAddonService.png',
            'thumb': poster or 'DefaultAddonService.png',
            'poster': poster,
            'fanart': fanart,
            'plot': '',
            'is_utility': True,
            'is_folder': False
        })

    items.append({
        'label': ADDON.getLocalizedString(30120),
        'action': f'history_tmdb_identify_search&original_query={urllib.parse.quote_plus(query)}',
        'icon': 'DefaultAddonVideo.png',
        'thumb': poster or 'DefaultAddonVideo.png',
        'poster': poster,
        'fanart': fanart,
        'plot': '',
        'is_utility': True,
        'is_folder': True
    })
    items.append({
        'label': ADDON.getLocalizedString(30072) if not is_watched else ADDON.getLocalizedString(30073),
        'action': f'history_mark&query={urllib.parse.quote_plus(query)}&watched={0 if is_watched else 1}&source={source or ""}',
        'icon': 'DefaultAddonVideo.png',
        'thumb': poster or 'DefaultAddonVideo.png',
        'poster': poster,
        'fanart': fanart,
        'plot': '',
        'is_utility': True,
        'is_folder': False
    })

    if trakt_token and enable_trakt_menu:
        items.append({
            'label': ADDON.getLocalizedString(30067),
            'action': f'trakt_search&query={urllib.parse.quote_plus(raw_title or query)}',
            'icon': 'DefaultAddonVideo.png',
            'thumb': poster or 'DefaultAddonVideo.png',
            'poster': poster,
            'fanart': fanart,
            'plot': plot,
            'is_folder': True
        })

    delete_lbl = ADDON.getLocalizedString(30134) if source == 'watchlist' else ADDON.getLocalizedString(30066)
    delete_act = f'watchlist_remove&query={urllib.parse.quote_plus(query)}' if source == 'watchlist' else f'history_delete&query={urllib.parse.quote_plus(query)}'
    if source and source != 'watchlist':
        delete_act += f'&source={urllib.parse.quote_plus(source)}'
    items.append({
        'label': delete_lbl,
        'action': delete_act,
        'icon': 'DefaultDelete.png',
        'thumb': poster or 'DefaultDelete.png',
        'poster': poster,
        'fanart': fanart,
        'plot': '',
        'is_utility': True,
        'is_folder': False
    })
    
    for it in items:
        lbl = it['label']
        act = it.get('action', '')
        icn = it['icon']
        is_utility = it.get('is_utility', False)
        stl = it.get('still')
        pos = it.get('poster') or poster
        fan = it.get('fanart') or fanart
        plt = it.get('plot') or plot
        yr = it.get('year') or (year if not is_utility else None)
        rt = it.get('rating') or (rating if not is_utility else None)
        dur = it.get('runtime') or (runtime if not is_utility else None)
        is_fld = it.get('is_folder', True)
        thm = it.get('thumb') or stl or pos or icn
        
        if it.get('custom_url'):
            url = it['custom_url']
        else:
            url = f"{sys.argv[0]}?action={act}"
        list_item = xbmcgui.ListItem(label=lbl)
        art = {'icon': icn, 'thumb': thm, 'fanart': fan}
        if stl:
            art['still'] = stl
            art['thumb'] = stl
            art['icon'] = stl
        elif pos:
            art['poster'] = pos
        if poster:
            art['season.poster'] = poster
            art['tvshow.poster'] = poster
        list_item.setArt(art)
        
        info_tag = list_item.getVideoInfoTag()
        info_tag.setTitle(lbl)
        if plt:
            info_tag.setPlot(str(plt))
        if it.get('season') is not None:
            info_tag.setSeason(int(it['season']))
        if it.get('episode') is not None:
            info_tag.setEpisode(int(it['episode']))
        if not is_utility:
            info_tag.setMediaType('episode' if (it.get('episode') is not None) else ('movie' if media_type == 'movie' else 'tvshow'))
            if yr:
                try:
                    info_tag.setYear(int(str(yr)[:4]))
                except (ValueError, TypeError):
                    pass
            if rt:
                try:
                    r_val = float(rt)
                    if r_val > 0:
                        try:
                            info_tag.setRating(r_val, default=True)
                        except TypeError:
                            info_tag.setRating(r_val)
                        try:
                            list_item.setInfo('video', {'rating': r_val})
                        except Exception:
                            pass
                except (ValueError, TypeError):
                    pass
            if dur:
                try:
                    info_tag.setDuration(int(dur) * 60)
                except (ValueError, TypeError):
                    pass
            if genres:
                info_tag.setGenres(genres if isinstance(genres, list) else [genres])
            
        xbmcplugin.addDirectoryItem(HANDLE, url, list_item, isFolder=is_fld)
        
    xbmcplugin.endOfDirectory(HANDLE, succeeded=True, updateListing=False, cacheToDisc=False)

def trakt_search(query=None):
    if not query:
        keyboard = xbmc.Keyboard('', ADDON.getLocalizedString(30067))
        keyboard.doModal()
        if keyboard.isConfirmed() and keyboard.getText():
            query = keyboard.getText().strip()
        if not query:
            if HANDLE >= 0:
                try:
                    xbmcplugin.endOfDirectory(HANDLE, succeeded=False)
                except Exception:
                    pass
            return

    if query:
        xbmcplugin.setPluginCategory(HANDLE, f"Trakt.tv: {query}")
        results = trakt.search_trakt(query)

        edit_label = f"[COLOR #01b4e4]{ADDON.getLocalizedString(30087)} ({query})...[/COLOR]"
        edit_url = f"{sys.argv[0]}?action=search_prefill&target=trakt&query={urllib.parse.quote_plus(query)}"
        edit_item = xbmcgui.ListItem(label=edit_label)
        edit_item.setArt({'icon': 'DefaultAddonsSearch.png', 'thumb': 'DefaultAddonsSearch.png', 'fanart': get_asset('fa-trakt.png')})
        xbmcplugin.addDirectoryItem(HANDLE, edit_url, edit_item, isFolder=False)

        if not results:
            xbmcgui.Dialog().notification("Trakt.tv", ADDON.getLocalizedString(30058), xbmcgui.NOTIFICATION_INFO, 3000)
            if HANDLE >= 0:
                xbmcplugin.endOfDirectory(HANDLE, succeeded=True)
            return

        import history
        watched_lookup = history.build_watched_lookup()

        for item in results:
            media_type = item.get('type')
            data = item.get(media_type, {})
            trakt_id = data.get('ids', {}).get('trakt')
            tmdb_item_id = data.get('ids', {}).get('tmdb')
            meta = get_trakt_localized(trakt_id, media_type) if trakt_id else {}
            
            title = meta.get('title') or data.get('title', '')
            en_title = meta.get('en_title') or data.get('title', '')
            tmdb_item_id = tmdb_item_id or meta.get('tmdb_id')
            year = meta.get('year') or data.get('year', '')
            overview = meta.get('overview') or data.get('overview', '')
            genres = meta.get('genres', []) or data.get('genres', [])
            rating = meta.get('rating') or data.get('rating', 0)
            runtime = meta.get('runtime') or data.get('runtime', 0)
            status = meta.get('status') or data.get('status', '')
            poster = meta.get('poster') or ('DefaultMovies.png' if media_type == 'movie' else 'DefaultTVShows.png')
            fanart = meta.get('fanart') or ''
            label = f"{title} ({year})" if year else title
            kodi_media_type = 'movie' if media_type == 'movie' else 'tvshow'
            genres_str = ', '.join(genres[:3]) if genres else ''

            plot_parts = []
            if overview:
                plot_parts.append(overview)
            if genres_str:
                plot_parts.append(f"[B]{ADDON.getLocalizedString(30114)}:[/B] {genres_str}")
            if runtime:
                unit = 'min/ep' if media_type == 'show' else 'min'
                plot_parts.append(f"[B]{ADDON.getLocalizedString(30115)}:[/B] {runtime} {unit}")
            if status:
                plot_parts.append(f"[B]{ADDON.getLocalizedString(30116)}:[/B] {status}")
            combined_plot = '\n'.join(plot_parts)

            is_item_watched = history.is_item_watched(
                kodi_media_type,
                tmdb_id=tmdb_item_id,
                titles=[title, en_title, data.get('title')],
                year=year,
                lookup=watched_lookup
            )
            list_item = _make_media_list_item(label, year, combined_plot, genres_str, rating, runtime, poster, fanart, kodi_media_type, is_watched=is_item_watched)
            en_ws_query = f"{en_title} {year}".strip() if (en_title and media_type == 'movie') else (en_title or None)
            tmdb_mtype = 'tv' if media_type == 'show' else 'movie'
            cm = []
            if trakt_id:
                cm.append((ADDON.getLocalizedString(30133), f'RunPlugin({sys.argv[0]}?action=watchlist_add&type={media_type}&id={trakt_id}&id_type=trakt&title={urllib.parse.quote_plus(title)}&year={year})'))
                cm.append((ADDON.getLocalizedString(30072), f'RunPlugin({sys.argv[0]}?action=trakt_mark&type={media_type}&id={trakt_id}&watched=1)'))
                cm.append((ADDON.getLocalizedString(30073), f'RunPlugin({sys.argv[0]}?action=trakt_mark&type={media_type}&id={trakt_id}&watched=0)'))
                if media_type == 'show':
                    cm.append((ADDON.getLocalizedString(30057), f'Container.Update({_build_search_url(title, en_query=en_ws_query, tmdb_id=tmdb_item_id, media_type=tmdb_mtype)})'))
                else:
                    ws_query = f"{title} {year}".strip()
                    cm.append((ADDON.getLocalizedString(30057), f'Container.Update({_build_search_url(ws_query, en_query=en_ws_query, tmdb_id=tmdb_item_id, media_type=tmdb_mtype)})'))
            list_item.addContextMenuItems(cm)

            if media_type == 'movie':
                ws_query = f"{title} {year}".strip()
                url = _build_search_url(ws_query, en_query=en_ws_query, tmdb_id=tmdb_item_id, media_type=tmdb_mtype)
                xbmcplugin.addDirectoryItem(HANDLE, url, list_item, isFolder=True)
            else:
                extra_en = f"&en_title={urllib.parse.quote_plus(en_title)}" if en_title else ""
                url = (f"{sys.argv[0]}?action=show_seasons"
                       f"&show_title={urllib.parse.quote_plus(title)}"
                       f"&trakt_id={trakt_id}"
                       f"&poster={urllib.parse.quote_plus(poster)}"
                       f"&fanart={urllib.parse.quote_plus(fanart)}"
                       f"{extra_en}")
                xbmcplugin.addDirectoryItem(HANDLE, url, list_item, isFolder=True)

        if HANDLE >= 0:
            xbmcplugin.endOfDirectory(HANDLE)

def show_changelog():
    changelog_path = os.path.join(ADDON_PATH, "changelog.txt")
    try:
        with open(changelog_path, 'r', encoding='utf-8') as f:
            changelog = f.read()
    except Exception as e:
        xbmc.log(f"StreamContinuum: Error reading changelog: {e}", xbmc.LOGWARNING)
        changelog = "Changelog momentálně není k dispozici."
    xbmcgui.Dialog().textviewer(ADDON.getAddonInfo('name') + ' - Changelog', changelog)

def show_trakt_watchlist():
    xbmcplugin.setPluginCategory(HANDLE, ADDON.getLocalizedString(30051))
    items = trakt.get_watchlist()
    if not items:
        xbmcgui.Dialog().notification("StreamContinuum", ADDON.getLocalizedString(30074), xbmcgui.NOTIFICATION_INFO, 3000)
        xbmcplugin.endOfDirectory(HANDLE, succeeded=False)
        return
        
    import history
    watched_lookup = history.build_watched_lookup()

    for item in items:
        media_type = item.get('type')
        meta_type = media_type 
        rating = 0
        runtime = 0
        genres_str = ''
        plot = ''
        poster = ''
        fanart = ''
        year = ''
        query = ''
        en_query = None
        tmdb_item_id = None
        watch_titles = []
        watch_season = None
        watch_episode = None

        if media_type == 'movie':
            movie = item.get('movie')
            trakt_id = movie.get('ids', {}).get('trakt')
            tmdb_item_id = movie.get('ids', {}).get('tmdb')
            meta = get_trakt_localized(trakt_id, 'movie') if trakt_id else {}
            tmdb_item_id = tmdb_item_id or meta.get('tmdb_id')
            title = meta.get('title') or movie.get('title')
            en_title = meta.get('en_title') or movie.get('title')
            year = meta.get('year') or movie.get('year')
            query = f"{title} {year}" if year else title
            en_query = (f"{en_title} {year}" if year else en_title) if en_title else None
            label = f"{title} ({year})" if year else title
            poster = meta.get('poster') or 'DefaultMovies.png'
            fanart = meta.get('fanart') or ''
            plot = meta.get('overview') or ''
            genres_str = ', '.join(meta.get('genres', [])) if meta.get('genres') else ''
            rating = meta.get('rating') or 0
            runtime = meta.get('runtime') or 0
            watch_titles = [title, en_title, movie.get('title')]
        elif media_type == 'show':
            show = item.get('show')
            trakt_id = show.get('ids', {}).get('trakt')
            tmdb_item_id = show.get('ids', {}).get('tmdb')
            meta = get_trakt_localized(trakt_id, 'show') if trakt_id else {}
            tmdb_item_id = tmdb_item_id or meta.get('tmdb_id')
            title = meta.get('title') or show.get('title')
            en_title = meta.get('en_title') or show.get('title')
            year = meta.get('year') or show.get('year')
            query = title
            en_query = en_title or None
            label = f"{title} ({year})" if year else title
            poster = meta.get('poster') or 'DefaultTVShows.png'
            fanart = meta.get('fanart') or ''
            plot = meta.get('overview') or ''
            genres_str = ', '.join(meta.get('genres', [])) if meta.get('genres') else ''
            rating = meta.get('rating') or 0
            runtime = meta.get('runtime') or 0
            meta_type = 'tvshow'
            watch_titles = [title, en_title, show.get('title')]
        elif media_type == 'episode':
            show = item.get('show')
            episode = item.get('episode')
            show_trakt_id = show.get('ids', {}).get('trakt')
            tmdb_item_id = show.get('ids', {}).get('tmdb')
            show_meta = get_trakt_localized(show_trakt_id, 'show') if show_trakt_id else {}
            tmdb_item_id = tmdb_item_id or show_meta.get('tmdb_id')
            episode_meta = get_trakt_localized(show_trakt_id, 'episode', season_num=episode.get('season'), episode_num=episode.get('number')) if show_trakt_id and episode.get('season') and episode.get('number') else {}
            show_title = show_meta.get('title') or show.get('title')
            en_show_title = show_meta.get('en_title') or show.get('title')
            show_year = show_meta.get('year') or show.get('year', '')
            ep_title_localized = episode_meta.get('title') or episode.get('title', ADDON.getLocalizedString(30108).format(episode.get('number', 0)))
            ep_overview_localized = episode_meta.get('overview') or episode.get('overview') or show_meta.get('overview') or ''
            label = f"{show_title} S{episode.get('season', 0):02d}E{episode.get('number', 0):02d} - {ep_title_localized}"
            query = f"{show_title} S{episode.get('season', 0):02d}E{episode.get('number', 0):02d}"
            en_query = f"{en_show_title} S{episode.get('season', 0):02d}E{episode.get('number', 0):02d}" if en_show_title else None
            year = show_year
            poster = show_meta.get('poster') or 'DefaultRecentlyAddedEpisodes.png'
            fanart = show_meta.get('fanart') or ''
            plot = ep_overview_localized
            genres_str = ', '.join(show_meta.get('genres', [])) if show_meta.get('genres') else ''
            rating = episode_meta.get('rating') or episode.get('rating') or show_meta.get('rating') or 0
            runtime = episode_meta.get('runtime') or episode.get('runtime') or show_meta.get('runtime') or 0
            meta_type = 'tvshow'
            watch_titles = [show_title, en_show_title, show.get('title')]
            watch_season = episode.get('season')
            watch_episode = episode.get('number')
        else:
            continue
            
        url = _build_search_url(query, en_query=en_query, tmdb_id=tmdb_item_id, media_type='movie' if meta_type == 'movie' else 'tv')
        is_item_watched = history.is_item_watched(
            media_type if media_type == 'episode' else ('movie' if meta_type == 'movie' else 'tvshow'),
            tmdb_id=tmdb_item_id,
            titles=watch_titles,
            year=year,
            season=watch_season,
            episode=watch_episode,
            lookup=watched_lookup
        )
        list_item = _make_media_list_item(label=label, year=year, plot=plot, genres_str=genres_str, rating=rating, runtime_min=runtime, poster=poster, fanart=fanart, media_type='movie' if meta_type == 'movie' else 'tvshow', is_watched=is_item_watched)
        cm = []
        trakt_item_id = item.get('movie', {}).get('ids', {}).get('trakt') if media_type == 'movie' else (item.get('show', {}).get('ids', {}).get('trakt') if media_type == 'show' else (item.get('episode', {}).get('ids', {}).get('trakt') if media_type == 'episode' else None))
        if trakt_item_id:
            cm.append((ADDON.getLocalizedString(30134), f'RunPlugin({sys.argv[0]}?action=watchlist_remove&type={media_type}&id={trakt_item_id}&id_type=trakt)'))
            cm.append((ADDON.getLocalizedString(30072), f'RunPlugin({sys.argv[0]}?action=trakt_mark&type={media_type}&id={trakt_item_id}&watched=1)'))
            cm.append((ADDON.getLocalizedString(30073), f'RunPlugin({sys.argv[0]}?action=trakt_mark&type={media_type}&id={trakt_item_id}&watched=0)'))
        list_item.addContextMenuItems(cm)
        xbmcplugin.addDirectoryItem(HANDLE, url, list_item, isFolder=True)
        
    xbmcplugin.endOfDirectory(HANDLE)

def show_trakt_playback(offset=0):
    offset = int(offset)
    PAGE_SIZE = 20
    xbmcplugin.setPluginCategory(HANDLE, ADDON.getLocalizedString(30050))
    playback_items = trakt.get_playback()
    progress_items = trakt.get_progress()
    combined_items = []
    seen_ids = set()
    
    for item in playback_items:
        media_type = item.get('type')
        trakt_id = item.get('movie', {}).get('ids', {}).get('trakt') if media_type == 'movie' else (item.get('episode', {}).get('ids', {}).get('trakt') if media_type == 'episode' else None)
        id_key = f"{media_type}_{trakt_id}"
        if trakt_id and id_key not in seen_ids:
            combined_items.append(item)
            seen_ids.add(id_key)
            
    for item in progress_items:
        episode = item.get('episode')
        trakt_id = episode.get('ids', {}).get('trakt')
        id_key = f"episode_{trakt_id}"
        if trakt_id and id_key not in seen_ids:
            combined_items.append(item)
            seen_ids.add(id_key)

    if not combined_items:
        xbmcgui.Dialog().notification("StreamContinuum", ADDON.getLocalizedString(30075), xbmcgui.NOTIFICATION_INFO, 3000)
        xbmcplugin.endOfDirectory(HANDLE, succeeded=False)
        return
        
    import history
    watched_lookup = history.build_watched_lookup()

    page_items = combined_items[offset:offset + PAGE_SIZE]
    for item in page_items:
        media_type = item.get('type')
        meta_type = media_type
        rating = 0
        runtime = 0
        genres_str = ''
        plot = ''
        poster = ''
        fanart = ''
        year = ''
        query = ''
        en_query = None
        tmdb_item_id = None
        watch_titles = []
        watch_season = None
        watch_episode = None
        
        if media_type == 'movie':
            movie = item.get('movie')
            trakt_id = movie.get('ids', {}).get('trakt')
            tmdb_item_id = movie.get('ids', {}).get('tmdb')
            meta = get_trakt_localized(trakt_id, 'movie') if trakt_id else {}
            tmdb_item_id = tmdb_item_id or meta.get('tmdb_id')
            title = meta.get('title') or movie.get('title')
            en_title = meta.get('en_title') or movie.get('title')
            year = meta.get('year') or movie.get('year')
            query = f"{title} {year}" if year else title
            en_query = (f"{en_title} {year}" if year else en_title) if en_title else None
            label = f"{title} ({year})" if year else title
            poster = meta.get('poster') or 'DefaultMovies.png'
            fanart = meta.get('fanart') or ''
            plot = meta.get('overview') or ''
            genres_str = ', '.join(meta.get('genres', [])) if meta.get('genres') else ''
            rating = meta.get('rating') or 0
            runtime = meta.get('runtime') or 0
            watch_titles = [title, en_title, movie.get('title')]
        elif media_type == 'episode':
            show = item.get('show')
            episode = item.get('episode')
            show_trakt_id = show.get('ids', {}).get('trakt')
            tmdb_item_id = show.get('ids', {}).get('tmdb')
            show_meta = get_trakt_localized(show_trakt_id, 'show') if show_trakt_id else {}
            tmdb_item_id = tmdb_item_id or show_meta.get('tmdb_id')
            episode_meta = get_trakt_localized(show_trakt_id, 'episode', season_num=episode.get('season'), episode_num=episode.get('number')) if show_trakt_id and episode.get('season') and episode.get('number') else {}
            show_title = show_meta.get('title') or show.get('title')
            en_show_title = show_meta.get('en_title') or show.get('title')
            show_year = show_meta.get('year') or show.get('year', '')
            ep_title_localized = episode_meta.get('title') or episode.get('title', ADDON.getLocalizedString(30108).format(episode.get('number', 0)))
            ep_overview_localized = episode_meta.get('overview') or episode.get('overview') or show_meta.get('overview') or ''
            label = f"{show_title} S{episode.get('season', 0):02d}E{episode.get('number', 0):02d} - {ep_title_localized}"
            query = f"{show_title} S{episode.get('season', 0):02d}E{episode.get('number', 0):02d}"
            en_query = f"{en_show_title} S{episode.get('season', 0):02d}E{episode.get('number', 0):02d}" if en_show_title else None
            year = show_year
            poster = show_meta.get('poster') or 'DefaultRecentlyAddedEpisodes.png'
            fanart = show_meta.get('fanart') or ''
            plot = ep_overview_localized
            genres_str = ', '.join(show_meta.get('genres', [])) if show_meta.get('genres') else ''
            rating = episode_meta.get('rating') or episode.get('rating') or show_meta.get('rating') or 0
            runtime = episode_meta.get('runtime') or episode.get('runtime') or show_meta.get('runtime') or 0
            meta_type = 'tvshow'
            watch_titles = [show_title, en_show_title, show.get('title')]
            watch_season = episode.get('season')
            watch_episode = episode.get('number')
        else:
            continue
            
        url = _build_search_url(query, en_query=en_query, tmdb_id=tmdb_item_id, media_type='movie' if meta_type == 'movie' else 'tv')
        is_item_watched = history.is_item_watched(
            media_type if media_type == 'episode' else ('movie' if meta_type == 'movie' else 'tvshow'),
            tmdb_id=tmdb_item_id,
            titles=watch_titles,
            year=year,
            season=watch_season,
            episode=watch_episode,
            lookup=watched_lookup
        )
        list_item = _make_media_list_item(label=label, year=year, plot=plot, genres_str=genres_str, rating=rating, runtime_min=runtime, poster=poster, fanart=fanart, media_type='movie' if meta_type == 'movie' else 'tvshow', is_watched=is_item_watched)
        cm = []
        trakt_item_id = item.get('movie', {}).get('ids', {}).get('trakt') if media_type == 'movie' else (item.get('episode', {}).get('ids', {}).get('trakt') if media_type == 'episode' else None)
        if trakt_item_id:
            cm.append((ADDON.getLocalizedString(30072), f'RunPlugin({sys.argv[0]}?action=trakt_mark&type={media_type}&id={trakt_item_id}&watched=1)'))
            cm.append((ADDON.getLocalizedString(30073), f'RunPlugin({sys.argv[0]}?action=trakt_mark&type={media_type}&id={trakt_item_id}&watched=0)'))
        list_item.addContextMenuItems(cm)
        xbmcplugin.addDirectoryItem(HANDLE, url, list_item, isFolder=True)
        
    if len(combined_items) > offset + PAGE_SIZE:
        next_offset = offset + PAGE_SIZE
        next_url = f"{sys.argv[0]}?action=trakt_playback&offset={next_offset}"
        next_label = ADDON.getLocalizedString(30117)
        li_next = xbmcgui.ListItem(label=f"[COLOR gray]>> {next_label} ({next_offset + 1}-{min(len(combined_items), next_offset + PAGE_SIZE)})[/COLOR]")
        li_next.setArt({'icon': 'DefaultFolder.png', 'thumb': 'DefaultFolder.png'})
        xbmcplugin.addDirectoryItem(HANDLE, next_url, li_next, isFolder=True)

    xbmcplugin.setContent(HANDLE, 'videos')
    xbmcplugin.endOfDirectory(HANDLE)

def search_prefill(query, target='webshare'):
    keyboard = xbmc.Keyboard(query or '', ADDON.getLocalizedString(30087))
    keyboard.doModal()
    if keyboard.isConfirmed():
        new_query = keyboard.getText().strip()
        if new_query:
            if target == 'tmdb':
                target_action = 'tmdb_search'
            elif target == 'trakt':
                target_action = 'trakt_search'
            else:
                target_action = 'search'
            xbmc.executebuiltin(f'Container.Update({sys.argv[0]}?action={target_action}&query={urllib.parse.quote_plus(new_query)},replace)')
    if HANDLE >= 0:
        try:
            xbmcplugin.endOfDirectory(HANDLE, succeeded=True)
        except Exception:
            pass

def tmdb_search_prompt():
    keyboard = xbmc.Keyboard('', ADDON.getLocalizedString(30130))
    keyboard.doModal()
    if keyboard.isConfirmed():
        query = keyboard.getText().strip()
        if query:
            xbmc.executebuiltin(f'Container.Update({sys.argv[0]}?action=tmdb_search&query={urllib.parse.quote_plus(query)})')

def show_tmdb_menu():
    xbmcplugin.setPluginCategory(HANDLE, ADDON.getLocalizedString(30099))
    fanart = get_asset('fa.png')
    items = [
        (ADDON.getLocalizedString(30096), 'tmdb_category&category=tv_tips&offset=0', 'DefaultTVShows.png', True),
        (ADDON.getLocalizedString(30097), 'tmdb_category&category=vod&offset=0', 'DefaultMovies.png', True),
        (ADDON.getLocalizedString(30098), 'tmdb_category&category=disks&offset=0', 'DefaultMovies.png', True),
        (ADDON.getLocalizedString(30138), 'tmdb_category&category=top_movies&offset=0', 'DefaultMovies.png', True),
        (ADDON.getLocalizedString(30139), 'tmdb_category&category=top_shows&offset=0', 'DefaultTVShows.png', True),
        (ADDON.getLocalizedString(30136), 'tmdb_genres_menu&media_type=movies', 'DefaultMovies.png', True),
        (ADDON.getLocalizedString(30137), 'tmdb_genres_menu&media_type=shows', 'DefaultTVShows.png', True),
        (ADDON.getLocalizedString(30140), 'tmdb_category&category=random_tips&offset=0', 'DefaultAddonVideo.png', True),
        (ADDON.getLocalizedString(30130), 'tmdb_search_prompt', 'DefaultAddonsSearch.png', False),
    ]
    for label, action, icon, is_fld in items:
        url = f"{sys.argv[0]}?action={action}"
        li = xbmcgui.ListItem(label=f"[COLOR #01b4e4]{label}[/COLOR]")
        li.setArt({'icon': icon, 'thumb': icon, 'fanart': fanart})
        xbmcplugin.addDirectoryItem(HANDLE, url, li, isFolder=is_fld)
    xbmcplugin.setContent(HANDLE, 'addons')
    xbmcplugin.endOfDirectory(HANDLE)

def show_tmdb_genres_menu(media_type):
    fanart = get_asset('fa.png')
    if media_type == 'movies':
        xbmcplugin.setPluginCategory(HANDLE, ADDON.getLocalizedString(30136))
        genres = [
            (30141, 28),     # Akční
            (30142, 12),     # Dobrodružné
            (30143, 16),     # Animované
            (30144, 35),     # Komedie
            (30145, 80),     # Krimi
            (30146, 99),     # Dokumentární
            (30147, 18),     # Drama
            (30148, 10751),  # Rodinné
            (30149, 14),     # Fantasy
            (30150, 27),     # Horor
            (30151, 9648),   # Mysteriózní
            (30152, 878),    # Sci-Fi
            (30153, 53),     # Thriller
            (30154, 10752),  # Válečné
            (30155, 37),     # Western
        ]
        icon = 'DefaultMovies.png'
    else:
        xbmcplugin.setPluginCategory(HANDLE, ADDON.getLocalizedString(30137))
        genres = [
            (30157, 10759),  # Akční a dobrodružné
            (30143, 16),     # Animované
            (30144, 35),     # Komedie
            (30145, 80),     # Krimi
            (30146, 99),     # Dokumentární
            (30147, 18),     # Drama
            (30148, 10751),  # Rodinné
            (30151, 9648),   # Mysteriózní
            (30156, 10765),  # Sci-Fi & Fantasy
            (30155, 37),     # Western
        ]
        icon = 'DefaultTVShows.png'
        
    for str_id, genre_id in genres:
        label = ADDON.getLocalizedString(str_id)
        url = f"{sys.argv[0]}?action=tmdb_category&category=genre&media_type={media_type}&genre_id={genre_id}&genre_name={urllib.parse.quote_plus(label)}&offset=0"
        li = xbmcgui.ListItem(label=f"[COLOR #01b4e4]{label}[/COLOR]")
        li.setArt({'icon': icon, 'thumb': icon, 'fanart': fanart})
        xbmcplugin.addDirectoryItem(HANDLE, url, li, isFolder=True)
        
    xbmcplugin.setContent(HANDLE, 'addons')
    xbmcplugin.endOfDirectory(HANDLE)

def show_tmdb_category(category, offset=0, media_type=None, genre_id=None, genre_name=None):
    if tmdb_module is None:
        xbmcgui.Dialog().notification('TMDb', ADDON.getLocalizedString(30103), xbmcgui.NOTIFICATION_ERROR, 3000)
        xbmcplugin.endOfDirectory(HANDLE, succeeded=False)
        return

    offset = int(offset)
    PAGE_SIZE = 20
    if category == 'tv_tips':
        all_items = tmdb_module.get_tv_tips(0)
        cat_label = ADDON.getLocalizedString(30100)
        content_type = 'episodes'
    elif category == 'vod':
        page = (offset // PAGE_SIZE) + 1
        all_items = tmdb_module.get_vod_premieres(page)
        cat_label = ADDON.getLocalizedString(30101)
        content_type = 'movies'
    elif category == 'disks':
        now = datetime.datetime.now()
        all_items = tmdb_module.get_disk_premieres(now.month, now.year)
        cat_label = ADDON.getLocalizedString(30102)
        content_type = 'movies'
    elif category == 'top_movies':
        page = (offset // PAGE_SIZE) + 1
        all_items = tmdb_module.get_top_rated('movie', page)
        cat_label = ADDON.getLocalizedString(30138)
        content_type = 'movies'
    elif category == 'top_shows':
        page = (offset // PAGE_SIZE) + 1
        all_items = tmdb_module.get_top_rated('tv', page)
        cat_label = ADDON.getLocalizedString(30139)
        content_type = 'tvshows'
    elif category == 'random_tips':
        all_items = tmdb_module.get_random_tips()
        cat_label = ADDON.getLocalizedString(30140)
        content_type = 'videos'
    elif category == 'genre':
        page = (offset // PAGE_SIZE) + 1
        raw_mtype = 'movie' if media_type == 'movies' else 'tv'
        all_items = tmdb_module.get_discover_by_genre(raw_mtype, genre_id, page)
        cat_label = f"{ADDON.getLocalizedString(30136 if media_type == 'movies' else 30137)}: {genre_name or ''}"
        content_type = 'movies' if media_type == 'movies' else 'tvshows'
    else:
        xbmcplugin.endOfDirectory(HANDLE, succeeded=False)
        return

    xbmcplugin.setPluginCategory(HANDLE, cat_label)
    if not all_items:
        xbmcgui.Dialog().notification('TMDb', ADDON.getLocalizedString(30104), xbmcgui.NOTIFICATION_WARNING, 3000)
        xbmcplugin.endOfDirectory(HANDLE, succeeded=False)
        return

    import history
    watched_lookup = history.build_watched_lookup()

    for item in all_items:
        raw_title = item.get('clean_title', item.get('title', ''))
        en_title = item.get('en_title', '')
        display_title = item.get('title', raw_title)
        year = item.get('year', '')
        plot = item.get('plot', '')
        info = item.get('info', '')
        poster = item.get('img', '')
        is_show = item.get('type') == 'show'
        tmdb_item_id = item.get('id')

        combined_plot = plot or ''
        if info and info not in combined_plot:
            combined_plot = f"[B]{info}[/B]\n\n{combined_plot}" if combined_plot else f"[B]{info}[/B]"

        label = f"{display_title} ({year})" if year else display_title
        kodi_type = 'tvshow' if is_show else 'movie'
        is_item_watched = history.is_item_watched(
            kodi_type,
            tmdb_id=tmdb_item_id,
            titles=[raw_title, en_title],
            year=year,
            lookup=watched_lookup
        )
        li = _make_media_list_item(label, year, combined_plot, info, None, None, poster, '', kodi_type, is_watched=is_item_watched)

        ws_query = f"{raw_title} {year}".strip() if not is_show else raw_title
        en_ws_query = (f"{en_title} {year}".strip() if not is_show else en_title) if en_title else None
        tmdb_mtype = 'tv' if is_show else 'movie'
        extra_en = f"&en_title={urllib.parse.quote_plus(en_title)}" if en_title else ""
        cm = []
        if is_show:
            cm.append((ADDON.getLocalizedString(30135), f"Container.Update({sys.argv[0]}?action=tmdb_show_seasons&title={urllib.parse.quote_plus(raw_title)}&year={year}&tmdb_id={tmdb_item_id or ''}{extra_en})"))
            cm.append((ADDON.getLocalizedString(30057), f"Container.Update({_build_search_url(raw_title, en_query=en_ws_query, tmdb_id=tmdb_item_id, media_type=tmdb_mtype)})"))
        else:
            cm.append((ADDON.getLocalizedString(30057), f"Container.Update({_build_search_url(ws_query, en_query=en_ws_query, tmdb_id=tmdb_item_id, media_type=tmdb_mtype)})"))
            
        if tmdb_item_id:
            cm.append((ADDON.getLocalizedString(30133), f"RunPlugin({sys.argv[0]}?action=watchlist_add&type={'show' if is_show else 'movie'}&id={tmdb_item_id}&id_type=tmdb&title={urllib.parse.quote_plus(raw_title)}&year={year})"))
            cm.append((ADDON.getLocalizedString(30072), f"RunPlugin({sys.argv[0]}?action=media_mark&type={'show' if is_show else 'movie'}&id={tmdb_item_id}&id_type=tmdb&title={urllib.parse.quote_plus(raw_title)}&year={year}&watched=1)"))
            cm.append((ADDON.getLocalizedString(30073), f"RunPlugin({sys.argv[0]}?action=media_mark&type={'show' if is_show else 'movie'}&id={tmdb_item_id}&id_type=tmdb&title={urllib.parse.quote_plus(raw_title)}&year={year}&watched=0)"))
        li.addContextMenuItems(cm)

        if is_show:
            url = (f"{sys.argv[0]}?action=tmdb_show_seasons"
                   f"&title={urllib.parse.quote_plus(raw_title)}&year={year}"
                   f"&tmdb_id={tmdb_item_id if tmdb_item_id is not None else ''}{extra_en}")
        else:
            url = _build_search_url(ws_query, en_query=en_ws_query, tmdb_id=tmdb_item_id, media_type=tmdb_mtype)

        xbmcplugin.addDirectoryItem(HANDLE, url, li, isFolder=True)

    if len(all_items) >= PAGE_SIZE and category not in ('tv_tips', 'disks', 'random_tips'):
        next_offset = offset + PAGE_SIZE
        extra_params = ""
        if category == 'genre':
            extra_params = f"&media_type={media_type}&genre_id={genre_id}&genre_name={urllib.parse.quote_plus(genre_name or '')}"
        next_url = f"{sys.argv[0]}?action=tmdb_category&category={category}&offset={next_offset}{extra_params}"
        li_next = xbmcgui.ListItem(label=f"[COLOR gray]>> {ADDON.getLocalizedString(30117)} ({next_offset + 1}-{next_offset + PAGE_SIZE})[/COLOR]")
        li_next.setArt({'icon': 'DefaultFolder.png', 'thumb': 'DefaultFolder.png'})
        xbmcplugin.addDirectoryItem(HANDLE, next_url, li_next, isFolder=True)

    xbmcplugin.setContent(HANDLE, content_type)
    xbmcplugin.endOfDirectory(HANDLE)

def show_tmdb_show_seasons(title, year='', tmdb_id=None, ws_base=None, en_title=None):
    xbmcplugin.setPluginCategory(HANDLE, f"{title} - {ADDON.getLocalizedString(30105)}")
    xbmc.log(f"StreamContinuum: show_tmdb_show_seasons called for title='{title}', year='{year}', tmdb_id='{tmdb_id}', ws_base='{ws_base}'", xbmc.LOGINFO)

    clean_tmdb_id = tmdb_id if (tmdb_id and str(tmdb_id).strip().lower() != 'none') else None

    if not clean_tmdb_id and tmdb_module and title:
        try:
            search_res = tmdb_module.search_tmdb(title)
            for s_item in search_res:
                if s_item.get('type') == 'show' and s_item.get('id'):
                    clean_tmdb_id = s_item.get('id')
                    if not en_title and s_item.get('en_title'):
                        en_title = s_item.get('en_title')
                    break
        except Exception as e:
            xbmc.log(f"StreamContinuum: Error searching TMDb ID for '{title}': {e}", xbmc.LOGWARNING)

    if clean_tmdb_id and tmdb_module:
        seasons_data = tmdb_module.get_show_seasons(clean_tmdb_id)
        if seasons_data:
            show_name = seasons_data.get('title') or title
            resolved_en_title = en_title or seasons_data.get('en_title') or ''
            poster = seasons_data.get('poster') or ''
            fanart = seasons_data.get('fanart') or ''
            seasons = seasons_data.get('seasons', [])
            show_runtime = seasons_data.get('runtime', 0)
            import history
            watched_ep_codes = history.get_watched_episodes_set(
                tmdb_id=clean_tmdb_id,
                ws_base=ws_base or show_name,
                alt_names=[title, show_name, resolved_en_title]
            )

            for season in seasons:
                season_num = season.get('season_number', 0)
                if season_num == 0:
                    continue
                ep_count = season.get('episode_count', 0)
                rating = season.get('rating', 0)
                overview = season.get('overview', '')
                season_name = season.get('name') or f"{ADDON.getLocalizedString(30105)} {season_num}"
                season_poster = season.get('poster') or poster
                
                label = season_name if not ep_count else f"{season_name} ({ep_count})"
                li = xbmcgui.ListItem(label=label)
                art = {'icon': 'DefaultTVShows.png', 'thumb': season_poster or 'DefaultTVShows.png'}
                if season_poster:
                    art['poster'] = season_poster
                art['fanart'] = fanart if fanart else get_asset('fa.png')
                li.setArt(art)
                
                info_tag = li.getVideoInfoTag()
                info_tag.setTitle(season_name)
                info_tag.setMediaType('season')
                info_tag.setSeason(season_num)
                if overview:
                    info_tag.setPlot(overview)
                if rating:
                    try:
                        info_tag.setRating(float(rating))
                    except (ValueError, TypeError):
                        pass
                if show_runtime:
                    try:
                        info_tag.setDuration(int(show_runtime) * 60)
                    except (ValueError, TypeError):
                        pass
                watched_in_season = _count_watched_episodes_in_season(watched_ep_codes, season_num)
                is_season_watched = bool(ep_count and watched_in_season >= ep_count)
                if ep_count:
                    try:
                        if hasattr(info_tag, 'setEpisodeCount'):
                            info_tag.setEpisodeCount(ep_count)
                    except Exception:
                        pass
                    li.setProperty('TotalEpisodes', str(ep_count))
                    li.setProperty('WatchedEpisodes', str(min(watched_in_season, ep_count)))
                    li.setProperty('UnWatchedEpisodes', str(max(0, ep_count - watched_in_season)))
                _apply_watched_state(li, info_tag, is_season_watched)

                cm = [
                    (ADDON.getLocalizedString(30133), f"RunPlugin({sys.argv[0]}?action=watchlist_add&type=show&id={clean_tmdb_id}&id_type=tmdb&title={urllib.parse.quote_plus(show_name)}&season={season_num})")
                ]
                li.addContextMenuItems(cm)
                    
                extra_ws = f"&ws_base={urllib.parse.quote_plus(ws_base)}" if ws_base else ""
                extra_en = f"&en_title={urllib.parse.quote_plus(resolved_en_title)}" if resolved_en_title else ""
                url = (f"{sys.argv[0]}?action=tmdb_show_episodes"
                       f"&show_title={urllib.parse.quote_plus(show_name)}"
                       f"&tmdb_id={clean_tmdb_id}"
                       f"&season={season_num}"
                       f"&poster={urllib.parse.quote_plus(season_poster)}"
                       f"&fanart={urllib.parse.quote_plus(fanart)}"
                       f"{extra_ws}{extra_en}")
                xbmcplugin.addDirectoryItem(HANDLE, url, li, isFolder=True)
                
            xbmcplugin.setContent(HANDLE, 'seasons')
            xbmcplugin.endOfDirectory(HANDLE)
            return

    trakt_id = None
    if clean_tmdb_id:
        try:
            trakt_id = trakt.get_trakt_id_from_tmdb_id(clean_tmdb_id, 'show')
        except Exception as e:
            xbmc.log(f"StreamContinuum: Error getting Trakt ID from TMDb ID '{clean_tmdb_id}': {e}", xbmc.LOGERROR)

    if not trakt_id and title:
        try:
            search_results = trakt.search_trakt(title)
            for res_item in search_results:
                if res_item.get('type') == 'show':
                    found_show = res_item.get('show', {})
                    candidate_id = found_show.get('ids', {}).get('trakt')
                    if candidate_id:
                        trakt_id = candidate_id
                        break
        except Exception as e:
            xbmc.log(f"StreamContinuum: Error searching Trakt by show title '{title}': {e}", xbmc.LOGERROR)

    if trakt_id:
        show_meta = {}
        try:
            show_meta = trakt.get_localized_metadata(trakt_id, 'show')
            poster = show_meta.get('poster', '')
            fanart = show_meta.get('fanart', '')
        except Exception as e:
            poster = ''
            fanart = ''
        final_show_title = show_meta.get('title') or title
        resolved_en = en_title or show_meta.get('en_title') or ''
        show_seasons(final_show_title, str(trakt_id), poster, fanart, ws_base=ws_base, en_title=resolved_en)
    else:
        ws_query = f"{title} {year}".strip()
        en_ws_query = f"{en_title} {year}".strip() if en_title else None
        xbmcplugin.endOfDirectory(HANDLE, succeeded=False)
        xbmc.executebuiltin(f'Container.Update({_build_search_url(ws_query, en_query=en_ws_query, tmdb_id=clean_tmdb_id, media_type="tv")},replace)')

def show_tmdb_show_episodes(show_title, tmdb_id, season_num, poster='', fanart='', ws_base=None, en_title=None):
    season_num = int(season_num)
    xbmcplugin.setPluginCategory(HANDLE, f"{show_title} - {ADDON.getLocalizedString(30105)} {season_num}")
    
    if not tmdb_module:
        xbmcgui.Dialog().notification('TMDb', ADDON.getLocalizedString(30103), xbmcgui.NOTIFICATION_ERROR, 3000)
        xbmcplugin.endOfDirectory(HANDLE, succeeded=False)
        return

    if (not poster or not fanart or not en_title) and tmdb_id and tmdb_module:
        try:
            s_details = tmdb_module.get_show_seasons(tmdb_id)
            if s_details:
                if not poster:
                    poster = s_details.get('poster') or ''
                if not fanart:
                    fanart = s_details.get('fanart') or ''
                if not en_title and s_details.get('en_title'):
                    en_title = s_details.get('en_title')
        except Exception:
            pass
        
    episodes = tmdb_module.get_season_episodes(tmdb_id, season_num)
    if not episodes:
        xbmcgui.Dialog().notification('StreamContinuum', ADDON.getLocalizedString(30107), xbmcgui.NOTIFICATION_ERROR, 3000)
        xbmcplugin.endOfDirectory(HANDLE, succeeded=False)
        return
        
    today = datetime.date.today()
    search_base = ws_base if (ws_base and ws_base.strip()) else show_title
    import history
    watched_ep_codes = history.get_watched_episodes_set(
        tmdb_id=tmdb_id,
        ws_base=search_base,
        alt_names=[show_title, en_title, ws_base]
    )

    for ep in episodes:
        ep_num = ep.get('episode_number', 0)
        ep_title = ep.get('name') or ADDON.getLocalizedString(30108).format(ep_num)
        overview = ep.get('overview', '')
        rating = ep.get('rating', 0)
        runtime = ep.get('runtime', 0)
        still = ep.get('still') or ''
        air_date = ep.get('air_date', '')

        formatted_date = ""
        is_future = False
        if air_date:
            dt = history._parse_iso_date(air_date)
            if dt is not None:
                formatted_date = dt.strftime('%d.%m.%Y')
                if dt > today:
                    is_future = True
            else:
                formatted_date = str(air_date)[:10]

        if formatted_date:
            date_label = f" [COLOR red]({formatted_date})[/COLOR]" if is_future else f" [COLOR gray]({formatted_date})[/COLOR]"
        else:
            date_label = ""

        rating_raw = float(rating) if rating else 0
        rating_percent = int(rating_raw * 10) if rating_raw > 0 else 0
        r_prefix = f"[{rating_percent}%] " if rating_percent > 0 else ""

        ws_query = f"{search_base} S{season_num:02d}E{ep_num:02d}"
        label = f"{r_prefix}S{season_num:02d}E{ep_num:02d} - {ep_title}{date_label}"

        li = xbmcgui.ListItem(label=label)
        art = {}
        if still:
            art['thumb'] = still
            art['icon'] = still
            art['still'] = still
        elif poster:
            art['thumb'] = poster
            art['icon'] = poster
            art['poster'] = poster
        else:
            art['icon'] = 'DefaultTVShows.png'
            art['thumb'] = 'DefaultTVShows.png'

        if poster:
            art['season.poster'] = poster
            art['tvshow.poster'] = poster

        art['fanart'] = fanart if fanart else get_asset('fa.png')
        li.setArt(art)

        info_tag = li.getVideoInfoTag()
        info_tag.setTitle(ep_title)
        info_tag.setMediaType('episode')
        info_tag.setSeason(season_num)
        info_tag.setEpisode(ep_num)

        ep_code = f"S{season_num:02d}E{ep_num:02d}"
        is_ep_watched = (ep_code in watched_ep_codes)
        if is_ep_watched:
            info_tag.setPlaycount(1)
            try:
                li.setInfo('video', {'playcount': 1, 'overlay': 7})
            except Exception:
                pass
        else:
            info_tag.setPlaycount(0)
            try:
                li.setInfo('video', {'playcount': 0, 'overlay': 0})
            except Exception:
                pass

        if overview:
            info_tag.setPlot(overview)
        if rating_raw > 0:
            try:
                info_tag.setRating(rating_raw, default=True)
            except TypeError:
                info_tag.setRating(rating_raw)
            except Exception:
                pass
            try:
                li.setInfo('video', {'rating': rating_raw})
            except Exception:
                pass
        if runtime:
            try:
                info_tag.setDuration(int(runtime) * 60)
            except (ValueError, TypeError):
                pass
        if air_date:
            try:
                if hasattr(info_tag, 'setFirstAired'):
                    info_tag.setFirstAired(str(air_date)[:10])
                elif hasattr(info_tag, 'setPremiered'):
                    info_tag.setPremiered(str(air_date)[:10])
            except Exception:
                pass

        en_ws_query = f"{en_title} S{season_num:02d}E{ep_num:02d}" if en_title else None
        ep_search_url = _build_search_url(ws_query, en_query=en_ws_query, tmdb_id=tmdb_id, media_type='tv')
        cm = [
            (ADDON.getLocalizedString(30057), f"Container.Update({ep_search_url})")
        ]
        if is_ep_watched:
            cm.append((ADDON.getLocalizedString(30073), f"RunPlugin({sys.argv[0]}?action=history_mark&query={urllib.parse.quote_plus(ws_query)}&watched=0&tmdb_id={tmdb_id or ''})"))
        else:
            cm.append((ADDON.getLocalizedString(30072), f"RunPlugin({sys.argv[0]}?action=history_mark&query={urllib.parse.quote_plus(ws_query)}&watched=1&tmdb_id={tmdb_id or ''})"))
        cm.append((ADDON.getLocalizedString(30133), f"RunPlugin({sys.argv[0]}?action=watchlist_add&type=show&id={tmdb_id}&id_type=tmdb&title={urllib.parse.quote_plus(show_title)}&season={season_num}&episode={ep_num})"))
        li.addContextMenuItems(cm)

        url = ep_search_url
        xbmcplugin.addDirectoryItem(HANDLE, url, li, isFolder=True)

    xbmcplugin.setContent(HANDLE, 'episodes')
    xbmcplugin.endOfDirectory(HANDLE, succeeded=True, updateListing=False, cacheToDisc=False)

def show_tmdb_search(query=None):
    if tmdb_module is None:
        xbmcgui.Dialog().notification('TMDb', ADDON.getLocalizedString(30103), xbmcgui.NOTIFICATION_ERROR, 3000)
        if HANDLE >= 0:
            xbmcplugin.endOfDirectory(HANDLE, succeeded=False)
        return

    if not query:
        keyboard = xbmc.Keyboard('', ADDON.getLocalizedString(30130))
        keyboard.doModal()
        if keyboard.isConfirmed() and keyboard.getText():
            query = keyboard.getText().strip()
        if not query:
            if HANDLE >= 0:
                try:
                    xbmcplugin.endOfDirectory(HANDLE, succeeded=False)
                except Exception:
                    pass
            return

    if query:
        xbmcplugin.setPluginCategory(HANDLE, f"{ADDON.getLocalizedString(30099)}: {query}")
        all_items = tmdb_module.search_tmdb(query)

        edit_label = f"[COLOR #01b4e4]{ADDON.getLocalizedString(30087)} ({query})...[/COLOR]"
        edit_url = f"{sys.argv[0]}?action=search_prefill&target=tmdb&query={urllib.parse.quote_plus(query)}"
        edit_item = xbmcgui.ListItem(label=edit_label)
        edit_item.setArt({'icon': 'DefaultAddonsSearch.png', 'thumb': 'DefaultAddonsSearch.png', 'fanart': get_asset('fa.png')})
        xbmcplugin.addDirectoryItem(HANDLE, edit_url, edit_item, isFolder=False)

        if not all_items:
            xbmcgui.Dialog().notification('TMDb', ADDON.getLocalizedString(30058), xbmcgui.NOTIFICATION_WARNING, 3000)
            if HANDLE >= 0:
                xbmcplugin.endOfDirectory(HANDLE, succeeded=True)
            return

        import history
        watched_lookup = history.build_watched_lookup()

        for item in all_items:
            raw_title = item.get('clean_title', item.get('title', ''))
            en_title = item.get('en_title', '')
            display_title = item.get('title', raw_title)
            year = item.get('year', '')
            plot = item.get('plot', '')
            info = item.get('info', '')
            poster = item.get('img', '')
            is_show = item.get('type') == 'show'
            tmdb_item_id = item.get('id')

            combined_plot = plot or ''
            if info and info not in combined_plot:
                combined_plot = f"[B]{info}[/B]\n\n{combined_plot}" if combined_plot else f"[B]{info}[/B]"

            label = f"{display_title} ({year})" if year else display_title
            kodi_type = 'tvshow' if is_show else 'movie'
            is_item_watched = history.is_item_watched(
                kodi_type,
                tmdb_id=tmdb_item_id,
                titles=[raw_title, en_title],
                year=year,
                lookup=watched_lookup
            )
            li = _make_media_list_item(label, year, combined_plot, info, None, None, poster, '', kodi_type, is_watched=is_item_watched)

            ws_query = f"{raw_title} {year}".strip() if not is_show else raw_title
            en_ws_query = (f"{en_title} {year}".strip() if not is_show else en_title) if en_title else None
            tmdb_mtype = 'tv' if is_show else 'movie'
            extra_en = f"&en_title={urllib.parse.quote_plus(en_title)}" if en_title else ""
            cm = []
            if is_show:
                cm.append((ADDON.getLocalizedString(30135), f"Container.Update({sys.argv[0]}?action=tmdb_show_seasons&title={urllib.parse.quote_plus(raw_title)}&year={year}&tmdb_id={tmdb_item_id or ''}{extra_en})"))
                cm.append((ADDON.getLocalizedString(30057), f"Container.Update({_build_search_url(raw_title, en_query=en_ws_query, tmdb_id=tmdb_item_id, media_type=tmdb_mtype)})"))
            else:
                cm.append((ADDON.getLocalizedString(30057), f"Container.Update({_build_search_url(ws_query, en_query=en_ws_query, tmdb_id=tmdb_item_id, media_type=tmdb_mtype)})"))
            
            if tmdb_item_id:
                cm.append((ADDON.getLocalizedString(30133), f"RunPlugin({sys.argv[0]}?action=watchlist_add&type={'show' if is_show else 'movie'}&id={tmdb_item_id}&id_type=tmdb&title={urllib.parse.quote_plus(raw_title)}&year={year})"))
                cm.append((ADDON.getLocalizedString(30072), f"RunPlugin({sys.argv[0]}?action=media_mark&type={'show' if is_show else 'movie'}&id={tmdb_item_id}&id_type=tmdb&title={urllib.parse.quote_plus(raw_title)}&year={year}&watched=1)"))
                cm.append((ADDON.getLocalizedString(30073), f"RunPlugin({sys.argv[0]}?action=media_mark&type={'show' if is_show else 'movie'}&id={tmdb_item_id}&id_type=tmdb&title={urllib.parse.quote_plus(raw_title)}&year={year}&watched=0)"))
            li.addContextMenuItems(cm)

            if is_show:
                url = (f"{sys.argv[0]}?action=tmdb_show_seasons"
                       f"&title={urllib.parse.quote_plus(raw_title)}&year={year}"
                       f"&tmdb_id={tmdb_item_id if tmdb_item_id is not None else ''}{extra_en}")
            else:
                url = _build_search_url(ws_query, en_query=en_ws_query, tmdb_id=tmdb_item_id, media_type=tmdb_mtype)

            xbmcplugin.addDirectoryItem(HANDLE, url, li, isFolder=True)

        if HANDLE >= 0:
            xbmcplugin.setContent(HANDLE, 'movies')
            xbmcplugin.endOfDirectory(HANDLE)

def show_seasons(show_title, trakt_id, poster='', fanart='', ws_base=None, en_title=None):
    xbmcplugin.setPluginCategory(HANDLE, f"{show_title} - {ADDON.getLocalizedString(30105)}")
    seasons = trakt.get_seasons(trakt_id)
    if not seasons:
        xbmcgui.Dialog().notification('StreamContinuum', ADDON.getLocalizedString(30106), xbmcgui.NOTIFICATION_ERROR, 3000)
        xbmcplugin.endOfDirectory(HANDLE, succeeded=False)
        return

    show_tmdb_id = None
    if trakt_id:
        try:
            show_meta = get_trakt_localized(trakt_id, 'show')
            if show_meta:
                show_tmdb_id = show_meta.get('tmdb_id')
                if not en_title and show_meta.get('en_title'):
                    en_title = show_meta.get('en_title')
        except Exception:
            pass
    import history
    watched_ep_codes = history.get_watched_episodes_set(
        tmdb_id=show_tmdb_id,
        ws_base=ws_base or show_title,
        alt_names=[show_title, en_title, ws_base]
    )

    for season in seasons:
        season_num = season.get('number', 0)
        if season_num == 0:
            continue
        
        season_meta = get_trakt_localized(trakt_id, 'season', season_num=season_num)
        ep_count = season_meta.get('episode_count') or season.get('episode_count', 0)
        rating = season_meta.get('rating') or season.get('rating', 0)
        rating_raw = float(rating) if rating else 0
        overview = season_meta.get('overview') or season.get('overview', '')
        season_title = season_meta.get('title') or f"{ADDON.getLocalizedString(30105)} {season_num}"

        label = season_title if not ep_count else f"{season_title}  ({ep_count})"
        li = xbmcgui.ListItem(label=label)
        art = {}
        if poster:
            art['poster'] = poster
            art['thumb'] = poster
            art['icon'] = poster
        art['fanart'] = fanart if fanart else get_asset('fa.png')
        li.setArt(art)

        info_tag = li.getVideoInfoTag()
        info_tag.setTitle(season_title)
        info_tag.setMediaType('season')
        info_tag.setSeason(season_num)
        if overview:
            info_tag.setPlot(overview)
        if rating_raw > 0:
            try:
                info_tag.setRating(rating_raw, default=True)
            except TypeError:
                info_tag.setRating(rating_raw)
            except Exception:
                pass
            try:
                li.setInfo('video', {'rating': rating_raw})
            except Exception:
                pass
        watched_in_season = _count_watched_episodes_in_season(watched_ep_codes, season_num)
        is_season_watched = bool(ep_count and watched_in_season >= ep_count)
        if ep_count:
            try:
                if hasattr(info_tag, 'setEpisodeCount'):
                    info_tag.setEpisodeCount(ep_count)
                    info_tag.setSeason(season_num)
            except Exception:
                pass
            li.setProperty('TotalEpisodes', str(ep_count))
            li.setProperty('WatchedEpisodes', str(min(watched_in_season, ep_count)))
            li.setProperty('UnWatchedEpisodes', str(max(0, ep_count - watched_in_season)))
        _apply_watched_state(li, info_tag, is_season_watched)

        cm = [
            (ADDON.getLocalizedString(30133), f"RunPlugin({sys.argv[0]}?action=watchlist_add&type=show&id={trakt_id}&id_type=trakt&title={urllib.parse.quote_plus(show_title)}&season={season_num})")
        ]
        li.addContextMenuItems(cm)

        extra_ws = f"&ws_base={urllib.parse.quote_plus(ws_base)}" if ws_base else ""
        extra_en = f"&en_title={urllib.parse.quote_plus(en_title)}" if en_title else ""
        url = (f"{sys.argv[0]}?action=show_episodes"
               f"&show_title={urllib.parse.quote_plus(show_title)}"
               f"&trakt_id={trakt_id}"
               f"&season={season_num}"
               f"&poster={urllib.parse.quote_plus(poster)}"
               f"&fanart={urllib.parse.quote_plus(fanart)}"
               f"{extra_ws}{extra_en}")
        xbmcplugin.addDirectoryItem(HANDLE, url, li, isFolder=True)

    xbmcplugin.setContent(HANDLE, 'seasons')
    xbmcplugin.endOfDirectory(HANDLE)

def show_episodes(show_title, trakt_id, season_num, poster='', fanart='', ws_base=None, en_title=None):
    season_num = int(season_num)
    xbmcplugin.setPluginCategory(HANDLE, f"{show_title} - {ADDON.getLocalizedString(30105)} {season_num}")

    show_tmdb_id = None
    if trakt_id:
        try:
            show_meta = get_trakt_localized(trakt_id, 'show')
            if show_meta:
                show_tmdb_id = show_meta.get('tmdb_id')
                if not poster:
                    poster = show_meta.get('poster') or ''
                if not fanart:
                    fanart = show_meta.get('fanart') or ''
                if not en_title and show_meta.get('en_title'):
                    en_title = show_meta.get('en_title')
        except Exception:
            pass

    episodes = trakt.get_episodes(trakt_id, season_num)
    if not episodes:
        xbmcgui.Dialog().notification('StreamContinuum', ADDON.getLocalizedString(30107), xbmcgui.NOTIFICATION_ERROR, 3000)
        xbmcplugin.endOfDirectory(HANDLE, succeeded=False)
        return

    today = datetime.date.today()
    search_base = ws_base if (ws_base and ws_base.strip()) else show_title
    import history
    watched_ep_codes = history.get_watched_episodes_set(
        tmdb_id=show_tmdb_id,
        ws_base=search_base,
        alt_names=[show_title, en_title, ws_base]
    )

    for episode in episodes:
        ep_num = episode.get('number', 0)
        episode_meta = get_trakt_localized(trakt_id, 'episode', season_num=season_num, episode_num=ep_num)
        ep_title = episode_meta.get('title') or episode.get('title', ADDON.getLocalizedString(30108).format(ep_num))
        overview = episode_meta.get('overview') or episode.get('overview', '')
        rating = episode_meta.get('rating') or episode.get('rating', 0)
        rating_raw = float(rating) if rating else 0
        rating_percent = int(rating_raw * 10) if rating_raw > 0 else 0
        r_prefix = f"[{rating_percent}%] " if rating_percent > 0 else ""
        runtime = episode_meta.get('runtime') or episode.get('runtime', 0)
        air_date = episode_meta.get('air_date') or episode.get('first_aired', '')

        formatted_date = ""
        is_future = False
        if air_date:
            dt = history._parse_iso_date(air_date)
            if dt is not None:
                formatted_date = dt.strftime('%d.%m.%Y')
                if dt > today:
                    is_future = True
            else:
                formatted_date = str(air_date)[:10]

        if formatted_date:
            date_label = f" [COLOR red]({formatted_date})[/COLOR]" if is_future else f" [COLOR gray]({formatted_date})[/COLOR]"
        else:
            date_label = ""

        ws_query = f"{search_base} S{season_num:02d}E{ep_num:02d}"
        label = f"{r_prefix}S{season_num:02d}E{ep_num:02d} - {ep_title}{date_label}"

        li = xbmcgui.ListItem(label=label)
        art = {}
        ep_still = episode_meta.get('still') or episode_meta.get('thumb') or episode_meta.get('screenshot')
        if ep_still:
            art['thumb'] = ep_still
            art['icon'] = ep_still
            art['still'] = ep_still
        elif poster:
            art['thumb'] = poster
            art['icon'] = poster
            art['poster'] = poster
        else:
            art['icon'] = 'DefaultTVShows.png'
            art['thumb'] = 'DefaultTVShows.png'

        if poster:
            art['season.poster'] = poster
            art['tvshow.poster'] = poster

        art['fanart'] = fanart if fanart else get_asset('fa.png')
        li.setArt(art)

        info_tag = li.getVideoInfoTag()
        info_tag.setTitle(ep_title)
        info_tag.setMediaType('episode')
        info_tag.setSeason(season_num)
        info_tag.setEpisode(ep_num)

        ep_code = f"S{season_num:02d}E{ep_num:02d}"
        is_ep_watched = (ep_code in watched_ep_codes)
        if is_ep_watched:
            info_tag.setPlaycount(1)
            try:
                li.setInfo('video', {'playcount': 1, 'overlay': 7})
            except Exception:
                pass
        else:
            info_tag.setPlaycount(0)
            try:
                li.setInfo('video', {'playcount': 0, 'overlay': 0})
            except Exception:
                pass

        if overview:
            info_tag.setPlot(overview)
        if rating_raw > 0:
            try:
                info_tag.setRating(rating_raw, default=True)
            except TypeError:
                info_tag.setRating(rating_raw)
            except Exception:
                pass
            try:
                li.setInfo('video', {'rating': rating_raw})
            except Exception:
                pass
        if runtime:
            try:
                info_tag.setDuration(int(runtime) * 60)
            except (ValueError, TypeError):
                pass
        if air_date:
            try:
                if hasattr(info_tag, 'setFirstAired'):
                    info_tag.setFirstAired(str(air_date)[:10])
                elif hasattr(info_tag, 'setPremiered'):
                    info_tag.setPremiered(str(air_date)[:10])
            except Exception:
                pass

        en_ws_query = f"{en_title} S{season_num:02d}E{ep_num:02d}" if en_title else None
        ep_search_url = _build_search_url(ws_query, en_query=en_ws_query, tmdb_id=show_tmdb_id, media_type='tv')
        cm = [
            (ADDON.getLocalizedString(30057), f"Container.Update({ep_search_url})")
        ]
        if is_ep_watched:
            cm.append((ADDON.getLocalizedString(30073), f"RunPlugin({sys.argv[0]}?action=history_mark&query={urllib.parse.quote_plus(ws_query)}&watched=0&tmdb_id={show_tmdb_id or ''})"))
        else:
            cm.append((ADDON.getLocalizedString(30072), f"RunPlugin({sys.argv[0]}?action=history_mark&query={urllib.parse.quote_plus(ws_query)}&watched=1&tmdb_id={show_tmdb_id or ''})"))
        cm.append((ADDON.getLocalizedString(30133), f"RunPlugin({sys.argv[0]}?action=watchlist_add&type=show&id={trakt_id}&id_type=trakt&title={urllib.parse.quote_plus(show_title)}&season={season_num}&episode={ep_num})"))
        li.addContextMenuItems(cm)

        url = ep_search_url
        xbmcplugin.addDirectoryItem(HANDLE, url, li, isFolder=True)

    xbmcplugin.setContent(HANDLE, 'episodes')
    xbmcplugin.endOfDirectory(HANDLE, succeeded=True, updateListing=False, cacheToDisc=False)

def show_trakt_discover_menu():
    xbmcplugin.setPluginCategory(HANDLE, ADDON.getLocalizedString(30109))
    fanart = get_asset('fa-trakt.png')
    items = [
        (ADDON.getLocalizedString(30055),       'trakt_discover&list_type=trending&media_type=movies&offset=0',     'DefaultMovies.png'),
        (ADDON.getLocalizedString(30110),       'trakt_discover&list_type=popular&media_type=movies&offset=0',      'DefaultMovies.png'),
        (ADDON.getLocalizedString(30111),       'trakt_discover&list_type=recommended&media_type=movies&offset=0',  'DefaultMovies.png'),
        (ADDON.getLocalizedString(30056),       'trakt_discover&list_type=trending&media_type=shows&offset=0',      'DefaultTVShows.png'),
        (ADDON.getLocalizedString(30112),       'trakt_discover&list_type=popular&media_type=shows&offset=0',       'DefaultTVShows.png'),
        (ADDON.getLocalizedString(30113),       'trakt_discover&list_type=recommended&media_type=shows&offset=0',   'DefaultTVShows.png'),
    ]
    for label, action, icon in items:
        url = f"{sys.argv[0]}?action={action}"
        li = xbmcgui.ListItem(label=f"[COLOR #9f42c6]{label}[/COLOR]")
        li.setArt({'icon': icon, 'thumb': icon, 'fanart': fanart})
        xbmcplugin.addDirectoryItem(HANDLE, url, li, isFolder=True)
    xbmcplugin.setContent(HANDLE, 'addons')
    xbmcplugin.endOfDirectory(HANDLE)

def show_trakt_discover(list_type, media_type, offset=0):
    offset = int(offset)
    PAGE_SIZE = 10
    discover_titles = {
        ('trending', 'movies'): 30055,
        ('popular', 'movies'): 30110,
        ('recommended', 'movies'): 30111,
        ('trending', 'shows'): 30056,
        ('popular', 'shows'): 30112,
        ('recommended', 'shows'): 30113,
    }
    list_label = ADDON.getLocalizedString(discover_titles.get((list_type, media_type), 30055))
    xbmcplugin.setPluginCategory(HANDLE, f"Trakt.tv - {list_label}")

    if list_type == 'trending':
        raw = trakt.get_trending(media_type)
        item_key = 'movie' if media_type == 'movies' else 'show'
        items = [r.get(item_key, {}) for r in raw if r.get(item_key)]
    elif list_type == 'popular':
        items = trakt.get_popular(media_type)
    elif list_type == 'recommended':
        items = trakt.get_recommended(media_type)
    else:
        items = []

    if not items:
        xbmcgui.Dialog().notification('Trakt.tv', ADDON.getLocalizedString(30118), xbmcgui.NOTIFICATION_WARNING, 3000)
        xbmcplugin.endOfDirectory(HANDLE, succeeded=False)
        return

    page_items = items[offset:offset + PAGE_SIZE]
    item_type_single = 'movie' if media_type == 'movies' else 'show'
    kodi_content = 'movies' if media_type == 'movies' else 'tvshows'
    kodi_media_type = 'movie' if media_type == 'movies' else 'tvshow'

    import history
    watched_lookup = history.build_watched_lookup()

    for item in page_items:
        trakt_id = item.get('ids', {}).get('trakt')
        tmdb_item_id = item.get('ids', {}).get('tmdb')
        meta = get_trakt_localized(trakt_id, item_type_single) if trakt_id else {}
        tmdb_item_id = tmdb_item_id or meta.get('tmdb_id')
        title = meta.get('title') or item.get('title', '')
        en_title = meta.get('en_title') or item.get('title', '')
        year = meta.get('year') or item.get('year', '')
        overview = meta.get('overview') or item.get('overview', '')
        genres = meta.get('genres', []) or item.get('genres', [])
        rating = meta.get('rating') or item.get('rating', 0)
        runtime = meta.get('runtime') or item.get('runtime', 0)
        status = meta.get('status') or item.get('status', '')
        poster = meta.get('poster') or ('DefaultMovies.png' if item_type_single == 'movie' else 'DefaultTVShows.png')
        fanart = meta.get('fanart') or ''
        label = f"{title} ({year})" if year else title
        genres_str = ', '.join(genres[:3]) if genres else ''

        plot_parts = []
        if overview:
            plot_parts.append(overview)
        if genres_str:
            plot_parts.append(f"[B]{ADDON.getLocalizedString(30114)}:[/B] {genres_str}")
        if runtime:
            unit = 'min/ep' if media_type == 'shows' else 'min'
            plot_parts.append(f"[B]{ADDON.getLocalizedString(30115)}:[/B] {runtime} {unit}")
        if status:
            plot_parts.append(f"[B]{ADDON.getLocalizedString(30116)}:[/B] {status}")
        combined_plot = '\n'.join(plot_parts)

        is_item_watched = history.is_item_watched(
            kodi_media_type,
            tmdb_id=tmdb_item_id,
            titles=[title, en_title, item.get('title')],
            year=year,
            lookup=watched_lookup
        )
        li = _make_media_list_item(label, year, combined_plot, genres_str, rating, runtime, poster, fanart, kodi_media_type, is_watched=is_item_watched)
        en_ws_query = (f"{en_title} {year}".strip() if item_type_single == 'movie' else en_title) if en_title else None
        tmdb_mtype = 'tv' if item_type_single == 'show' else 'movie'
        cm = []
        if trakt_id:
            cm.append((ADDON.getLocalizedString(30133), f'RunPlugin({sys.argv[0]}?action=watchlist_add&type={item_type_single}&id={trakt_id}&id_type=trakt&title={urllib.parse.quote_plus(title)}&year={year})'))
            cm.append((ADDON.getLocalizedString(30072), f'RunPlugin({sys.argv[0]}?action=trakt_mark&type={item_type_single}&id={trakt_id}&watched=1)'))
            cm.append((ADDON.getLocalizedString(30073), f'RunPlugin({sys.argv[0]}?action=trakt_mark&type={item_type_single}&id={trakt_id}&watched=0)'))
            if item_type_single == 'show':
                cm.append((ADDON.getLocalizedString(30057), f'Container.Update({_build_search_url(title, en_query=en_ws_query, tmdb_id=tmdb_item_id, media_type=tmdb_mtype)})'))
            else:
                ws_query = f"{title} {year}".strip()
                cm.append((ADDON.getLocalizedString(30057), f'Container.Update({_build_search_url(ws_query, en_query=en_ws_query, tmdb_id=tmdb_item_id, media_type=tmdb_mtype)})'))
        li.addContextMenuItems(cm)

        if item_type_single == 'movie':
            ws_query = f"{title} {year}".strip()
            url = _build_search_url(ws_query, en_query=en_ws_query, tmdb_id=tmdb_item_id, media_type=tmdb_mtype)
            xbmcplugin.addDirectoryItem(HANDLE, url, li, isFolder=True)
        else:
            extra_en = f"&en_title={urllib.parse.quote_plus(en_title)}" if en_title else ""
            url = (f"{sys.argv[0]}?action=show_seasons"
                   f"&show_title={urllib.parse.quote_plus(title)}"
                   f"&trakt_id={trakt_id}"
                   f"&poster={urllib.parse.quote_plus(poster)}"
                   f"&fanart={urllib.parse.quote_plus(fanart)}"
                   f"{extra_en}")
            xbmcplugin.addDirectoryItem(HANDLE, url, li, isFolder=True)

    if len(items) > offset + PAGE_SIZE:
        next_offset = offset + PAGE_SIZE
        next_url = (f"{sys.argv[0]}?action=trakt_discover"
                    f"&list_type={list_type}&media_type={media_type}&offset={next_offset}")
        next_label = ADDON.getLocalizedString(30117)
        li_next = xbmcgui.ListItem(label=f"[COLOR gray]>> {next_label} ({next_offset + 1}-{next_offset + PAGE_SIZE})[/COLOR]")
        li_next.setArt({'icon': 'DefaultFolder.png', 'thumb': 'DefaultFolder.png'})
        xbmcplugin.addDirectoryItem(HANDLE, next_url, li_next, isFolder=True)

    xbmcplugin.setContent(HANDLE, kodi_content)
    xbmcplugin.endOfDirectory(HANDLE)

def history_tmdb_identify_search(original_query, custom_query=None):
    if tmdb_module is None:
        xbmcgui.Dialog().notification('TMDb', ADDON.getLocalizedString(30103), xbmcgui.NOTIFICATION_ERROR, 3000)
        xbmcplugin.endOfDirectory(HANDLE, succeeded=False)
        return

    import history
    search_term = custom_query.strip() if (custom_query and custom_query.strip()) else history.get_base_name(original_query)
    xbmcplugin.setPluginCategory(HANDLE, f"{ADDON.getLocalizedString(30120)}: {search_term}")
    xbmc.log(f"StreamContinuum: Searching TMDb for '{original_query}', search_term='{search_term}'", xbmc.LOGINFO)
    all_items = tmdb_module.search_tmdb(search_term)
    if not all_items and search_term != original_query and not custom_query:
        xbmc.log(f"StreamContinuum: Searching TMDb fallback with raw query '{original_query}'", xbmc.LOGINFO)
        all_items = tmdb_module.search_tmdb(original_query)

    edit_label = f"[COLOR #01b4e4]{ADDON.getLocalizedString(30087)} TMDb ({search_term})...[/COLOR]"
    edit_url = f"{sys.argv[0]}?action=history_tmdb_custom_search&original_query={urllib.parse.quote_plus(original_query)}&prefill={urllib.parse.quote_plus(search_term)}"
    edit_item = xbmcgui.ListItem(label=edit_label)
    edit_item.setArt({'icon': 'DefaultAddonsSearch.png', 'thumb': 'DefaultAddonsSearch.png', 'fanart': get_asset('fa.png')})
    xbmcplugin.addDirectoryItem(HANDLE, edit_url, edit_item, isFolder=False)

    if not all_items:
        xbmcgui.Dialog().notification('TMDb', ADDON.getLocalizedString(30128), xbmcgui.NOTIFICATION_WARNING, 3000)
        xbmcplugin.endOfDirectory(HANDLE, succeeded=True)
        return

    for item in all_items:
        raw_title = item.get('clean_title', item.get('title', ''))
        display_title = item.get('title', raw_title)
        year = item.get('year', '')
        plot = item.get('plot', '')
        poster_from_search = item.get('img', '')
        backdrop_path = item.get('backdrop_path', '')
        is_show = item.get('type') == 'show'
        kodi_type = 'tvshow' if is_show else 'movie'

        full_tmdb_meta = {}
        if item.get('id'):
            trakt_media_type_param = 'show' if is_show else 'movie'
            full_tmdb_meta = trakt.get_localized_metadata(
                item_id=item.get('id'), 
                media_type=trakt_media_type_param, 
                id_type='tmdb'
            )
        
        final_title = full_tmdb_meta.get('title') or raw_title
        if history.has_non_latin(final_title) or not final_title:
            if raw_title and not history.has_non_latin(raw_title):
                final_title = raw_title
            else:
                final_title = history.get_base_name(original_query)
        final_title = history.sanitize_title(final_title)
        final_year = full_tmdb_meta.get('year') or year
        final_plot = full_tmdb_meta.get('overview') or plot
        final_genres = full_tmdb_meta.get('genres', [])
        final_rating = full_tmdb_meta.get('rating') or item.get('vote_average')
        final_runtime = full_tmdb_meta.get('runtime')
        final_poster = full_tmdb_meta.get('poster') or poster_from_search
        final_fanart = full_tmdb_meta.get('fanart') or backdrop_path

        li = _make_media_list_item(
            label=f"{final_title} ({final_year})" if final_year else final_title,
            year=final_year,
            plot=final_plot,
            genres_str=', '.join(final_genres),
            rating=final_rating,
            runtime_min=final_runtime,
            poster=final_poster,
            fanart=final_fanart,
            media_type=kodi_type
        )

        url = f"{sys.argv[0]}?action=assign_tmdb_data_to_history&original_query={urllib.parse.quote_plus(original_query)}&tmdb_id={item.get('id')}&media_type={kodi_type}"
        xbmcplugin.addDirectoryItem(HANDLE, url, li, isFolder=False)

    xbmcplugin.setContent(HANDLE, 'movies' if any(i.get('type') == 'movie' for i in all_items) else 'tvshows')
    xbmcplugin.endOfDirectory(HANDLE)

def _safe_int_conversion(value):
    try:
        return int(value)
    except (ValueError, TypeError):
        return None

def _safe_float_conversion(value):
    try:
        return float(value)
    except (ValueError, TypeError):
        return None

def assign_tmdb_data_to_history(original_query, tmdb_id, media_type):
    import history
    if not original_query or not tmdb_id:
        xbmcgui.Dialog().notification("StreamContinuum", ADDON.getLocalizedString(30127), xbmcgui.NOTIFICATION_ERROR, 3000)
        if HANDLE >= 0:
            try:
                xbmcplugin.endOfDirectory(HANDLE, succeeded=False)
            except Exception:
                pass
        return

    trakt_media_type = 'show' if media_type in ('tvshow', 'tv', 'show') else 'movie'
    meta = trakt.get_localized_metadata(item_id=tmdb_id, media_type=trakt_media_type, id_type='tmdb')
    
    if tmdb_module:
        if trakt_media_type == 'show':
            show_data = tmdb_module.get_show_seasons(tmdb_id)
            if show_data:
                if not meta.get('title'):
                    meta['title'] = show_data.get('title')
                if not meta.get('overview'):
                    meta['overview'] = show_data.get('overview')
                if not meta.get('poster'):
                    meta['poster'] = show_data.get('poster')
                if not meta.get('fanart'):
                    meta['fanart'] = show_data.get('fanart')
                if not meta.get('runtime') and show_data.get('runtime'):
                    meta['runtime'] = show_data.get('runtime')
                if not meta.get('genres') and show_data.get('genres'):
                    meta['genres'] = show_data.get('genres')

    raw_title = meta.get('title')
    title = history.sanitize_title(raw_title)
    if history.has_non_latin(title) or not title:
        title = history.get_base_name(original_query)
    year = meta.get('year')
    plot = meta.get('overview')
    genres = meta.get('genres', [])
    rating = meta.get('rating')
    runtime = meta.get('runtime')
    poster = meta.get('poster')
    fanart = meta.get('fanart')

    tmdb_data = {
        'tmdb_id': _safe_int_conversion(tmdb_id),
        'media_type': 'tvshow' if trakt_media_type == 'show' else 'movie',
        'title': title,
        'year': _safe_int_conversion(year),
        'plot': plot or '',
        'genres': genres if isinstance(genres, list) else [],
        'rating': _safe_float_conversion(rating),
        'runtime': _safe_int_conversion(runtime),
        'poster': poster or '',
        'fanart': fanart or ''
    }
    
    success = history.update_history_with_tmdb_data(original_query, tmdb_data)
    if success:
        # Okamžitě prověřit navazující epizodu pro nově ztotožněný seriál a zařadit do watchlistu
        try:
            target_id = tmdb_data.get('tmdb_id')
            history.check_and_update_next_episodes(force=True, target_tmdb_id=target_id)
        except Exception as _sync_ep_err:
            xbmc.log(f"StreamContinuum: Error checking next episodes after TMDb identify: {_sync_ep_err}", xbmc.LOGWARNING)
        try:
            import sync
            sync.sync_history_bg(silent=True, force=True, reason="tmdb_identified")
        except Exception:
            pass
        xbmcgui.Dialog().notification("StreamContinuum", ADDON.getLocalizedString(30126), xbmcgui.NOTIFICATION_INFO, 2000)
        if HANDLE >= 0:
            try:
                xbmcplugin.endOfDirectory(HANDLE, succeeded=True)
            except Exception:
                pass
        xbmc.executebuiltin(f'Container.Update({sys.argv[0]}?action=history_menu&query={urllib.parse.quote_plus(original_query)},replace)')
    else:
        xbmcgui.Dialog().notification("StreamContinuum", ADDON.getLocalizedString(30127), xbmcgui.NOTIFICATION_ERROR, 3000)
        if HANDLE >= 0:
            try:
                xbmcplugin.endOfDirectory(HANDLE, succeeded=False)
            except Exception:
                pass

def history_mark_watched(query, watched, source=None, tmdb_id=None):
    import history
    if not query:
        return
    is_watched = bool(watched)
    history.set_watched_status(query, is_watched)

    clean_tid = _safe_int_conversion(tmdb_id)
    if clean_tid and tmdb_module and is_watched:
        try:
            hist_item = history.get_history_item(query)
            if hist_item and not hist_item.get('tmdb_id'):
                is_show_q = hist_item.get('media_type') in ('tvshow', 'tv', 'show') or history.is_series(query)
                meta_src = tmdb_module.get_show_seasons(clean_tid) if is_show_q else (tmdb_module.get_movie_details(clean_tid) if hasattr(tmdb_module, 'get_movie_details') else None)
                if meta_src:
                    history.update_history_with_tmdb_data(query, {
                        'tmdb_id': clean_tid,
                        'media_type': 'tvshow' if is_show_q else 'movie',
                        'title': meta_src.get('title') or history.get_base_name(query),
                        'year': _safe_int_conversion(meta_src.get('year')),
                        'plot': meta_src.get('overview') or '',
                        'genres': meta_src.get('genres', []) or [],
                        'rating': _safe_float_conversion(meta_src.get('rating')),
                        'runtime': _safe_int_conversion(meta_src.get('runtime')),
                        'poster': meta_src.get('poster') or '',
                        'fanart': meta_src.get('fanart') or '',
                    })
        except Exception as e:
            xbmc.log(f"StreamContinuum: Optional TMDb enrichment in history_mark_watched failed: {e}", xbmc.LOGWARNING)
    
    if _is_trakt_enabled():
        hist_item = history.get_history_item(query)
        if hist_item and hist_item.get('tmdb_id'):
            tmdb_id_val = hist_item.get('tmdb_id')
            is_show = hist_item.get('media_type') in ('tvshow', 'tv', 'show') or history.is_series(query)
            media_type = 'show' if is_show else 'movie'
            trakt_id = trakt.get_trakt_id_from_tmdb_id(tmdb_id_val, media_type)
            if trakt_id:
                if is_watched:
                    trakt.mark_watched(media_type, trakt_id)
                else:
                    trakt.mark_unwatched(media_type, trakt_id)
                    
    if is_watched:
        try:
            history.check_and_update_next_episodes(force=True)
        except Exception:
            pass

    try:
        import sync
        sync.sync_history_bg(silent=True, force=True, reason="history_mark_watched")
    except Exception:
        pass
            
    xbmcgui.Dialog().notification("StreamContinuum", ADDON.getLocalizedString(30085), xbmcgui.NOTIFICATION_INFO, 1500)
    if source == 'watchlist':
        xbmc.executebuiltin(f'Container.Update({sys.argv[0]}?action=watchlist&_t={int(time.time())},replace)')
    else:
        xbmc.executebuiltin('Container.Refresh')


def media_mark_watched(media_type, item_id, watched, id_type='tmdb', title=None, year=None):
    import history
    is_watched = bool(watched)
    is_show = media_type in ('show', 'tv', 'tvshow')
    clean_tid = _safe_int_conversion(item_id) if id_type == 'tmdb' else None

    meta_src = None
    if clean_tid and tmdb_module:
        try:
            if is_show:
                meta_src = tmdb_module.get_show_seasons(clean_tid)
            elif hasattr(tmdb_module, 'get_movie_details'):
                meta_src = tmdb_module.get_movie_details(clean_tid)
        except Exception as e:
            xbmc.log(f"StreamContinuum: media_mark_watched TMDb lookup error: {e}", xbmc.LOGWARNING)

    resolved_title = (meta_src.get('title') if meta_src else None) or title or ''
    resolved_year = (meta_src.get('year') if meta_src else None) or _safe_int_conversion(year)

    all_items = history.get_history(deduplicate=True)
    existing_item = None
    for it in all_items:
        it_tid = _safe_int_conversion(it.get('tmdb_id'))
        if clean_tid and it_tid and clean_tid == it_tid:
            existing_item = it
            break
    if not existing_item and resolved_title:
        norm_t = history.normalize_match_key(resolved_title)
        for it in all_items:
            it_is_tv = it.get('media_type') in ('tvshow', 'tv', 'show') or history.is_series(it.get('query'))
            if it_is_tv == is_show:
                if norm_t and (norm_t == history.normalize_match_key(it.get('ws_base') or it.get('query')) or norm_t in history._extract_candidate_names(it)):
                    existing_item = it
                    break

    local_updated = False
    if is_watched:
        target_query = None
        if is_show:
            base_name = (existing_item.get('ws_base') if existing_item else None) or resolved_title
            last_s, last_e = 1, 1
            found_aired = False
            if clean_tid and tmdb_module and meta_src and meta_src.get('seasons'):
                today = datetime.date.today()
                show_status = meta_src.get('status', '')
                pos_seasons = sorted(
                    [s for s in meta_src.get('seasons', []) if (s.get('season_number') or 0) > 0],
                    key=lambda x: x.get('season_number') or 0,
                    reverse=True
                )
                for s_obj in pos_seasons:
                    s_num = s_obj.get('season_number')
                    s_eps = tmdb_module.get_season_episodes(clean_tid, s_num) or []
                    for ep in sorted(s_eps, key=lambda x: x.get('episode_number') or 0, reverse=True):
                        ep_num = ep.get('episode_number') or 0
                        if ep_num <= 0:
                            continue
                        aired, _ = history.is_episode_aired(
                            ep,
                            season_meta=s_obj,
                            season_eps=s_eps,
                            show_status=show_status,
                            target_episode=ep_num,
                            today=today
                        )
                        if aired:
                            last_s, last_e = s_num, ep_num
                            found_aired = True
                            break
                    if found_aired:
                        break
            if not found_aired and existing_item and existing_item.get('season') and existing_item.get('episode'):
                last_s = int(existing_item['season'])
                last_e = int(existing_item['episode'])
            if base_name:
                target_query = f"{base_name} S{last_s:02d}E{last_e:02d}"
        else:
            if existing_item and existing_item.get('query'):
                target_query = existing_item['query']
            elif resolved_title:
                target_query = f"{resolved_title} {resolved_year}".strip() if resolved_year else resolved_title

        if target_query:
            local_updated = history.set_watched_status(target_query, True)
            if clean_tid or meta_src:
                tmdb_data = {
                    'tmdb_id': clean_tid,
                    'media_type': 'tvshow' if is_show else 'movie',
                    'title': resolved_title or history.get_base_name(target_query),
                    'year': _safe_int_conversion(resolved_year),
                    'plot': (meta_src.get('overview') if meta_src else '') or '',
                    'genres': (meta_src.get('genres', []) if meta_src else []) or [],
                    'rating': _safe_float_conversion(meta_src.get('rating') if meta_src else None),
                    'runtime': _safe_int_conversion(meta_src.get('runtime') if meta_src else None),
                    'poster': (meta_src.get('poster') if meta_src else '') or '',
                    'fanart': (meta_src.get('fanart') if meta_src else '') or '',
                }
                history.update_history_with_tmdb_data(target_query, tmdb_data)
            if is_show:
                try:
                    history.check_and_update_next_episodes(force=True, target_tmdb_id=clean_tid)
                except Exception:
                    pass
    else:
        if existing_item and existing_item.get('query'):
            local_updated = history.set_watched_status(existing_item['query'], False)
        else:
            local_updated = True

    try:
        import sync
        sync.sync_history_bg(silent=True, force=True, reason="media_mark")
    except Exception:
        pass

    if _is_trakt_enabled() and item_id:
        try:
            trakt_mtype = 'show' if is_show else 'movie'
            if is_watched:
                trakt.mark_watched(trakt_mtype, item_id, id_type=id_type)
            else:
                trakt.mark_unwatched(trakt_mtype, item_id, id_type=id_type)
        except Exception as e:
            xbmc.log(f"StreamContinuum: Optional Trakt sync in media_mark_watched failed: {e}", xbmc.LOGWARNING)

    if local_updated:
        xbmcgui.Dialog().notification("StreamContinuum", ADDON.getLocalizedString(30085), xbmcgui.NOTIFICATION_INFO, 1500)
        xbmc.executebuiltin('Container.Refresh')
    else:
        xbmcgui.Dialog().notification("StreamContinuum", ADDON.getLocalizedString(30086), xbmcgui.NOTIFICATION_ERROR, 2000)

def run():
    params = dict(urllib.parse.parse_qsl(sys.argv[2][1:])) if len(sys.argv) > 2 else {}
    action = params.get('action')

    if action == 'play':
        play(params.get('ident'), params.get('query'), params.get('title'))
        return
    elif action == 'show_changelog':
        show_changelog()
        return
    elif action == 'settings':
        ADDON.setSetting('about_version', ADDON.getAddonInfo('version'))
        try:
            last_check_ts = ADDON.getSetting('ws_vip_last_check_ts')
            now = time.time()
            if not last_check_ts or (now - float(last_check_ts) > 3600):
                webshare.check_vip_status()
        except Exception:
            pass
        ADDON.openSettings()
        if HANDLE >= 0:
            try:
                xbmcplugin.endOfDirectory(HANDLE, succeeded=False)
            except Exception:
                pass
        return
    elif action == 'ws_refresh_status':
        info = webshare.check_vip_status(force_refresh=True)
        st = info.get('status')
        if st == 'unconfigured':
            xbmcgui.Dialog().notification("Webshare", ADDON.getLocalizedString(30048), xbmcgui.NOTIFICATION_WARNING, 3000)
        elif st == 'auth_failed':
            xbmcgui.Dialog().notification("Webshare", ADDON.getLocalizedString(30176), xbmcgui.NOTIFICATION_ERROR, 4000)
        elif st == 'ok':
            if info.get('vip'):
                days = info.get('vip_days', 0)
                until = f" (do {info.get('vip_until')})" if info.get('vip_until') else ""
                xbmcgui.Dialog().notification("Webshare VIP", f"{ADDON.getLocalizedString(30174)}: {days} dní{until}", xbmcgui.NOTIFICATION_INFO, 4000)
            else:
                xbmcgui.Dialog().notification("Webshare VIP", ADDON.getLocalizedString(30175), xbmcgui.NOTIFICATION_WARNING, 4000)
        else:
            xbmcgui.Dialog().notification("Webshare", str(info.get('message', 'Chyba')), xbmcgui.NOTIFICATION_ERROR, 3000)
        return
    elif action == 'trakt_auth':
        trakt.authenticate()
        return
    elif action == 'trakt_refresh':
        user_info = trakt.get_user_info()
        if user_info:
            username = user_info.get('username', ADDON.getLocalizedString(30077))
            ADDON.setSetting('trakt_username', username)
            xbmcgui.Dialog().notification("Trakt.tv", f"{ADDON.getLocalizedString(30078)}: {username}", xbmcgui.NOTIFICATION_INFO)
        else:
            xbmcgui.Dialog().notification("Trakt.tv", ADDON.getLocalizedString(30079), xbmcgui.NOTIFICATION_ERROR)
        return
    elif action == 'trakt_logout':
        ADDON.setSetting('trakt_token', '')
        ADDON.setSetting('trakt_username', ADDON.getLocalizedString(30048))
        xbmcgui.Dialog().notification("Trakt.tv", ADDON.getLocalizedString(30080), xbmcgui.NOTIFICATION_INFO)
        return
    elif action == 'paste_from_clipboard':
        target = params.get('target')
        try:
            clipboard = xbmc.getClipboard()
            if clipboard:
                ADDON.setSetting(target, clipboard)
                xbmcgui.Dialog().notification("StreamContinuum", f"{ADDON.getLocalizedString(30081)} {target}", xbmcgui.NOTIFICATION_INFO)
            else:
                xbmcgui.Dialog().ok(ADDON.getLocalizedString(30082), ADDON.getLocalizedString(30083))
        except AttributeError:
            xbmcgui.Dialog().ok(ADDON.getLocalizedString(30082), ADDON.getLocalizedString(30084))
        return
    elif action == 'speedtest':
        dialog = xbmcgui.DialogProgress()
        dialog.create("Webshare Speedtest", ADDON.getLocalizedString(30159))
        try:
            res = webshare.run_speedtest(dialog)
            dialog.close()
            if res:
                avg_mbs = res['avg_mbs']
                s_45 = (avg_mbs * 2700) / 1024.0
                m_90 = (avg_mbs * 5400) / 1024.0
                m_150 = (avg_mbs * 9000) / 1024.0
                msg = (
                    f"[B]{ADDON.getLocalizedString(30160)}[/B]\n\n"
                    f"• {ADDON.getLocalizedString(30060)}: [COLOR green]{res['avg_mbps']:.2f} Mbps[/COLOR] ({res['avg_mbs']:.2f} MB/s)\n"
                    f"• {ADDON.getLocalizedString(30161)}: {res['peak_mbps']:.2f} Mbps\n"
                    f"• {ADDON.getLocalizedString(30162)}: {res['ping_ms']:.0f} ms\n"
                    f"• {ADDON.getLocalizedString(30163)}: {res['total_bytes'] / (1024*1024):.1f} MB ({res['duration']:.1f} s)\n\n"
                    f"[B]{ADDON.getLocalizedString(30164)}:[/B]\n"
                    f"• {ADDON.getLocalizedString(30165)}: {ADDON.getLocalizedString(30168)} [COLOR yellow]{s_45:.1f} GB[/COLOR]\n"
                    f"• {ADDON.getLocalizedString(30166)}: {ADDON.getLocalizedString(30168)} [COLOR yellow]{m_90:.1f} GB[/COLOR]\n"
                    f"• {ADDON.getLocalizedString(30167)}: {ADDON.getLocalizedString(30168)} [COLOR yellow]{m_150:.1f} GB[/COLOR]"
                )
                xbmcgui.Dialog().ok("Webshare Speedtest", msg)
            else:
                xbmcgui.Dialog().notification("Webshare Speedtest", "Měření rychlosti se nezdařilo nebo bylo zrušeno.", xbmcgui.NOTIFICATION_WARNING, 3000)
        except Exception as e:
            try:
                dialog.close()
            except Exception:
                pass
            xbmcgui.Dialog().notification("Webshare Speedtest", f"Chyba při testu rychlosti: {e}", xbmcgui.NOTIFICATION_ERROR, 3000)
        return
    elif action == 'sync_history':
        import sync
        if sync.sync_history(silent=False, force=True, reason="manual_settings"):
            xbmcgui.Dialog().notification("StreamContinuum", "Historie synchronizována", xbmcgui.NOTIFICATION_INFO)
        else:
            xbmcgui.Dialog().notification("StreamContinuum", "Chyba synchronizace", xbmcgui.NOTIFICATION_ERROR)
        return
    elif action == 'sync_history_silent':
        import sync
        sync.sync_history_bg(silent=True, force=True, reason="action_silent")
        return
    elif action == 'export_settings':
        keyboard = xbmc.Keyboard('', 'Zadejte PIN pro šifrování')
        keyboard.doModal()
        if keyboard.isConfirmed() and keyboard.getText():
            import sync
            success, msg = sync.export_settings(keyboard.getText())
            if success:
                xbmcgui.Dialog().notification("StreamContinuum", "Nastavení exportováno", xbmcgui.NOTIFICATION_INFO)
            else:
                xbmcgui.Dialog().notification("StreamContinuum", msg or "Chyba exportu", xbmcgui.NOTIFICATION_ERROR)
        return
    elif action == 'import_settings':
        keyboard = xbmc.Keyboard('', 'Zadejte PIN pro dešifrování')
        keyboard.doModal()
        if keyboard.isConfirmed() and keyboard.getText():
            import sync
            success, msg = sync.import_settings(keyboard.getText())
            if success:
                xbmcgui.Dialog().notification("StreamContinuum", "Nastavení importováno", xbmcgui.NOTIFICATION_INFO)
            else:
                xbmcgui.Dialog().notification("StreamContinuum", msg or "Chyba importu", xbmcgui.NOTIFICATION_ERROR)
        return
    elif action == 'watchlist_add':
        media_type = params.get('type')
        item_id = params.get('id')
        id_type = params.get('id_type', 'trakt')
        title = params.get('title')
        year = params.get('year')
        query = params.get('query')
        season_param = params.get('season')
        episode_param = params.get('episode')
        
        import history
        if season_param and episode_param:
            target_query = query or f"{title} S{int(season_param):02d}E{int(episode_param):02d}"
        elif season_param:
            target_query = query or f"{title} S{int(season_param):02d}E01"
        else:
            target_query = query or (f"{title} {year}".strip() if (title and year and media_type != 'show') else title)

        if target_query:
            tmdb_id_val = None
            if id_type == 'tmdb' and item_id:
                try:
                    tmdb_id_val = int(item_id)
                except (ValueError, TypeError):
                    pass
            elif id_type == 'trakt' and item_id:
                try:
                    trakt_meta = get_trakt_localized(item_id, media_type)
                    if trakt_meta and trakt_meta.get('tmdb_id'):
                        tmdb_id_val = int(trakt_meta['tmdb_id'])
                except Exception:
                    pass

            if not tmdb_id_val and title and tmdb_module:
                try:
                    search_res = tmdb_module.search_tmdb(title)
                    for s_item in search_res:
                        expected_type = 'show' if media_type in ('show', 'tv', 'tvshow') else 'movie'
                        if s_item.get('type') == expected_type and s_item.get('id'):
                            tmdb_id_val = int(s_item.get('id'))
                            break
                except Exception:
                    pass
            tmdb_data = {
                'tmdb_id': tmdb_id_val,
                'media_type': 'tvshow' if media_type in ('show', 'tv', 'tvshow') else 'movie',
                'title': title,
                'year': int(year) if (year and str(year).isdigit()) else None,
                'season': int(season_param) if (season_param and str(season_param).isdigit()) else None,
                'episode': int(episode_param) if (episode_param and str(episode_param).isdigit()) else None
            }
            if tmdb_id_val and tmdb_module:
                if media_type in ('show', 'tv', 'tvshow'):
                    show_details = tmdb_module.get_show_seasons(tmdb_id_val)
                    if show_details:
                        tmdb_data['title'] = show_details.get('title') or title
                        tmdb_data['plot'] = show_details.get('overview')
                        tmdb_data['poster'] = show_details.get('poster')
                        tmdb_data['fanart'] = show_details.get('fanart')
                        tmdb_data['runtime'] = show_details.get('runtime')
                        tmdb_data['genres'] = show_details.get('genres', [])
                elif media_type == 'movie' and hasattr(tmdb_module, 'get_movie_details'):
                    movie_details = tmdb_module.get_movie_details(tmdb_id_val)
                    if movie_details:
                        tmdb_data['title'] = movie_details.get('title') or title
                        tmdb_data['plot'] = movie_details.get('overview')
                        tmdb_data['poster'] = movie_details.get('poster')
                        tmdb_data['fanart'] = movie_details.get('fanart')
                        tmdb_data['runtime'] = movie_details.get('runtime')
                        tmdb_data['genres'] = movie_details.get('genres', [])
            wl_res = history.add_to_watchlist_local(target_query, tmdb_data)
            if isinstance(wl_res, dict) and not wl_res.get('added'):
                reason = wl_res.get('reason')
                if reason == 'unreleased':
                    ep_code_label = f"S{wl_res['season']:02d}E{wl_res['episode']:02d}"
                    rel_dt = wl_res.get('air_date')
                    if rel_dt:
                        msg = ADDON.getLocalizedString(30199).format(ep_code_label, rel_dt.strftime('%d.%m.%Y'))
                    else:
                        msg = ADDON.getLocalizedString(30200).format(ep_code_label)
                    xbmcgui.Dialog().notification("StreamContinuum", msg, xbmcgui.NOTIFICATION_INFO, 5000)
                elif reason == 'none':
                    xbmcgui.Dialog().notification("StreamContinuum", ADDON.getLocalizedString(30190), xbmcgui.NOTIFICATION_INFO, 3000)
                return
            
        if _is_trakt_enabled():
            trakt.add_to_watchlist(media_type, item_id, id_type=id_type)
            
        try:
            import sync
            sync.sync_history_bg(silent=True, force=True, reason="watchlist_add")
        except Exception:
            pass

        xbmcgui.Dialog().notification("StreamContinuum", ADDON.getLocalizedString(30085), xbmcgui.NOTIFICATION_INFO, 2000)
        return
    elif action == 'watchlist_add_from_history':
        query = params.get('query')
        if query:
            import history
            hist_item = history.get_history_item(query)
            tmdb_data = None
            if hist_item:
                tmdb_data = {
                    'tmdb_id': hist_item.get('tmdb_id'),
                    'media_type': hist_item.get('media_type') or ('tvshow' if history.is_series(query) else 'movie'),
                    'title': hist_item.get('title'),
                    'year': hist_item.get('year'),
                    'plot': hist_item.get('plot'),
                    'poster': hist_item.get('poster'),
                    'still': hist_item.get('still'),
                    'fanart': hist_item.get('fanart'),
                    'rating': hist_item.get('rating'),
                    'runtime': hist_item.get('runtime'),
                    'genres': hist_item.get('genres', [])
                }
            wl_res = history.add_to_watchlist_local(query, tmdb_data)
            if isinstance(wl_res, dict) and not wl_res.get('added'):
                reason = wl_res.get('reason')
                if reason == 'unreleased':
                    ep_code_label = f"S{wl_res['season']:02d}E{wl_res['episode']:02d}"
                    rel_dt = wl_res.get('air_date')
                    if rel_dt:
                        msg = ADDON.getLocalizedString(30199).format(ep_code_label, rel_dt.strftime('%d.%m.%Y'))
                    else:
                        msg = ADDON.getLocalizedString(30200).format(ep_code_label)
                    xbmcgui.Dialog().notification("StreamContinuum", msg, xbmcgui.NOTIFICATION_INFO, 5000)
                elif reason == 'none':
                    xbmcgui.Dialog().notification("StreamContinuum", ADDON.getLocalizedString(30190), xbmcgui.NOTIFICATION_INFO, 3000)
                return
            try:
                import sync
                sync.sync_history_bg(silent=True, force=True, reason="watchlist_add_from_history")
            except Exception:
                pass
            xbmcgui.Dialog().notification("StreamContinuum", ADDON.getLocalizedString(30085), xbmcgui.NOTIFICATION_INFO, 2000)
        return
    elif action == 'watchlist_remove':
        media_type = params.get('type')
        item_id = params.get('id')
        id_type = params.get('id_type', 'trakt')
        query = params.get('query')
        if query:
            import history
            history.set_watched_status(query, True)
        if _is_trakt_enabled() and item_id:
            trakt.remove_from_watchlist(media_type, item_id, id_type=id_type)
        try:
            import sync
            sync.sync_history_bg(silent=True, force=True, reason="watchlist_remove")
        except Exception:
            pass
        xbmcgui.Dialog().notification("StreamContinuum", ADDON.getLocalizedString(30085), xbmcgui.NOTIFICATION_INFO, 2000)
        xbmc.executebuiltin(f'Container.Update({sys.argv[0]}?action=watchlist&_t={int(time.time())},replace)')
        return
    elif action == 'watchlist_refresh':
        import history
        p_dialog = xbmcgui.DialogProgressBG()
        try:
            p_dialog.create("StreamContinuum", ADDON.getLocalizedString(30189))
            updated = history.check_and_update_next_episodes(force=True)
            p_dialog.close()
            if updated:
                xbmcgui.Dialog().notification("StreamContinuum", ADDON.getLocalizedString(30188), xbmcgui.NOTIFICATION_INFO, 2500)
            else:
                xbmcgui.Dialog().notification("StreamContinuum", ADDON.getLocalizedString(30190), xbmcgui.NOTIFICATION_INFO, 2000)
        except Exception as e:
            try:
                p_dialog.close()
            except Exception:
                pass
            xbmc.log(f"StreamContinuum: Manual watchlist refresh error: {e}", xbmc.LOGWARNING)
        if HANDLE >= 0:
            try:
                xbmcplugin.endOfDirectory(HANDLE, succeeded=False)
            except Exception:
                pass
        xbmc.executebuiltin(f'Container.Update({sys.argv[0]}?action=watchlist&_t={int(time.time())},replace)')
        return
    elif action == 'media_mark':
        media_mark_watched(
            media_type=params.get('type'),
            item_id=params.get('id'),
            watched=(params.get('watched') == '1'),
            id_type=params.get('id_type', 'tmdb'),
            title=params.get('title'),
            year=params.get('year')
        )
        return
    elif action == 'trakt_mark':
        media_type = params.get('type')
        item_id = params.get('id')
        id_type = params.get('id_type', 'trakt')
        watched = params.get('watched') == '1'
        if not _is_trakt_enabled():
            media_mark_watched(
                media_type=media_type,
                item_id=item_id,
                watched=watched,
                id_type=id_type,
                title=params.get('title'),
                year=params.get('year')
            )
            return
        if watched:
            success = trakt.mark_watched(media_type, item_id, id_type=id_type)
        else:
            success = trakt.mark_unwatched(media_type, item_id, id_type=id_type)
        if success:
            xbmcgui.Dialog().notification("Trakt.tv", ADDON.getLocalizedString(30085), xbmcgui.NOTIFICATION_INFO, 2000)
        else:
            xbmcgui.Dialog().notification("Trakt.tv", ADDON.getLocalizedString(30086), xbmcgui.NOTIFICATION_ERROR, 2000)
        return
    elif action == 'history_mark':
        history_mark_watched(
            params.get('query'),
            params.get('watched') == '1',
            source=params.get('source'),
            tmdb_id=params.get('tmdb_id')
        )
        if HANDLE >= 0:
            try:
                xbmcplugin.endOfDirectory(HANDLE, succeeded=True)
            except Exception:
                pass
        return
    elif action == 'history_delete':
        import history
        history.delete_from_history(params.get('query'))
        try:
            import sync
            sync.sync_history_bg(silent=True, force=True, reason="history_delete")
        except Exception:
            pass
        src = params.get('source')
        target_action = 'watchlist' if src == 'watchlist' else 'history'
        xbmc.executebuiltin(f'Container.Update({sys.argv[0]}?action={target_action}&_t={int(time.time())},replace)')
        if HANDLE >= 0:
            try:
                xbmcplugin.endOfDirectory(HANDLE, succeeded=True)
            except Exception:
                pass
        return
    elif action == 'history_edit':
        old_query = params.get('query')
        keyboard = xbmc.Keyboard(old_query or '', ADDON.getLocalizedString(30087))
        keyboard.doModal()
        if keyboard.isConfirmed():
            new_query = keyboard.getText().strip()
            if new_query and new_query != old_query:
                import history
                history.update_history_item(old_query, new_query)
                xbmc.executebuiltin(f'Container.Update({sys.argv[0]}?action=history_menu&query={urllib.parse.quote_plus(new_query)},replace)')
        if HANDLE >= 0:
            try:
                xbmcplugin.endOfDirectory(HANDLE, succeeded=True)
            except Exception:
                pass
        return
    elif action == 'history_tmdb_custom_search':
        orig_q = params.get('original_query', '')
        prefill = params.get('prefill', '')
        keyboard = xbmc.Keyboard(prefill, "Hledat na TMDb pro ztotožnění")
        keyboard.doModal()
        if keyboard.isConfirmed():
            new_search_term = keyboard.getText().strip()
            if new_search_term:
                xbmc.executebuiltin(f'Container.Update({sys.argv[0]}?action=history_tmdb_identify_search&original_query={urllib.parse.quote_plus(orig_q)}&custom_query={urllib.parse.quote_plus(new_search_term)},replace)')
        if HANDLE >= 0:
            try:
                xbmcplugin.endOfDirectory(HANDLE, succeeded=True)
            except Exception:
                pass
        return
    elif action == 'assign_tmdb_data_to_history':
        assign_tmdb_data_to_history(
            original_query=params.get('original_query'),
            tmdb_id=params.get('tmdb_id'),
            media_type=params.get('media_type')
        )
        return
    elif action == 'search_prompt':
        search_prompt()
        return
    elif action == 'search_prefill':
        search_prefill(params.get('query', ''), target=params.get('target', 'webshare'))
        return
    elif action == 'tmdb_search_prompt':
        tmdb_search_prompt()
        return
    elif action == 'history_list_replace':
        if HANDLE >= 0:
            try:
                xbmcplugin.endOfDirectory(HANDLE, succeeded=True)
            except Exception:
                pass
        xbmc.executebuiltin(f'Container.Update({sys.argv[0]}?action=history_list&_t={int(time.time())},replace)')
        return
    elif action == 'watchlist_list_replace':
        if HANDLE >= 0:
            try:
                xbmcplugin.endOfDirectory(HANDLE, succeeded=True)
            except Exception:
                pass
        xbmc.executebuiltin(f'Container.Update({sys.argv[0]}?action=watchlist&_t={int(time.time())},replace)')
        return

    if HANDLE < 0:
        if not action:
            addon_id = ADDON.getAddonInfo('id')
            xbmc.executebuiltin(f'ActivateWindow(Videos, plugin://{addon_id}/, return)')
        return

    if action:
        if _is_trakt_enabled():
            trakt_user = ADDON.getSetting('trakt_username')
            if not trakt_user or trakt_user == ADDON.getLocalizedString(30048):
                user_info = trakt.get_user_info()
                if user_info:
                    ADDON.setSetting('trakt_username', user_info.get('username', ADDON.getLocalizedString(30077)))

    if not action:
        check_vip_warning()
        try:
            import sync
            sync.sync_history_bg(silent=True, force=False, reason="addon_startup")
        except Exception:
            pass
        list_categories()
    elif action == 'watchlist':
        show_watchlist()
    elif action == 'trakt_menu':
        trakt_menu()
    elif action == 'trakt_search_menu':
        trakt_search()
    elif action == 'search':
        search(
            params.get('query'),
            en_query=params.get('en_query'),
            tmdb_id=params.get('tmdb_id'),
            media_type=params.get('media_type')
        )
    elif action == 'trending_movies':
        xbmcgui.Dialog().ok("StreamContinuum", f"{ADDON.getLocalizedString(30055)} (WIP)")
        xbmcplugin.endOfDirectory(HANDLE, succeeded=False)
    elif action == 'trending_shows':
        xbmcgui.Dialog().ok("StreamContinuum", f"{ADDON.getLocalizedString(30056)} (WIP)")
        xbmcplugin.endOfDirectory(HANDLE, succeeded=False)
    elif action == 'trakt_watchlist':
        show_trakt_watchlist()
    elif action == 'trakt_playback':
        show_trakt_playback(params.get('offset', 0))
    elif action == 'trakt_search':
        trakt_search(params.get('query', ''))
    elif action == 'history':
        show_history()
    elif action == 'history_list':
        show_history(force_list=True)
    elif action == 'history_menu':
        history_menu(
            params.get('query'),
            show_full_history_link=(params.get('from_open_last') == '1' or params.get('show_full') == '1'),
            source=params.get('source')
        )
    elif action == 'history_tmdb_identify_search':
        history_tmdb_identify_search(params.get('original_query', ''), params.get('custom_query'))
    elif action == 'tmdb_menu':
        show_tmdb_menu()
    elif action == 'tmdb_genres_menu':
        show_tmdb_genres_menu(params.get('media_type', 'movies'))
    elif action == 'tmdb_category':
        show_tmdb_category(
            params.get('category'),
            params.get('offset', 0),
            media_type=params.get('media_type'),
            genre_id=params.get('genre_id'),
            genre_name=params.get('genre_name')
        )
    elif action == 'tmdb_show_seasons':
        show_tmdb_show_seasons(params.get('title', ''), params.get('year', ''), params.get('tmdb_id'), ws_base=params.get('ws_base'), en_title=params.get('en_title'))
    elif action == 'tmdb_show_episodes':
        show_tmdb_show_episodes(params.get('show_title', ''), params.get('tmdb_id'), params.get('season', 1), params.get('poster', ''), params.get('fanart', ''), ws_base=params.get('ws_base'), en_title=params.get('en_title'))
    elif action == 'tmdb_search':
        show_tmdb_search(params.get('query'))
    elif action == 'show_seasons':
        show_seasons(params.get('show_title', ''), params.get('trakt_id', ''), params.get('poster', ''), params.get('fanart', ''), ws_base=params.get('ws_base'), en_title=params.get('en_title'))
    elif action == 'show_episodes':
        show_episodes(params.get('show_title', ''), params.get('trakt_id', ''), params.get('season', 1), params.get('poster', ''), params.get('fanart', ''), ws_base=params.get('ws_base'), en_title=params.get('en_title'))
    elif action == 'trakt_discover_menu':
        show_trakt_discover_menu()
    elif action == 'trakt_discover':
        show_trakt_discover(params.get('list_type', 'trending'), params.get('media_type', 'movies'), params.get('offset', 0))
    else:
        xbmcplugin.endOfDirectory(HANDLE, succeeded=False)

if __name__ == '__main__':
    run()
