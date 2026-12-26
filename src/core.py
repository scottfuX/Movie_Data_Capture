import os.path
import pathlib
import re
import shutil
import sys
import time
import unicodedata
from enum import IntEnum
from dataclasses import dataclass
from typing import Tuple, Optional

from PIL import Image
from io import BytesIO
from datetime import datetime
# from videoprops import get_video_properties

from adc_function import *
from scraper import get_data_from_json
from number_parser import is_uncensored
from image_processing import cutImage


# ========================================================================
# 版本类型枚举和优先级定义
# ========================================================================
class VersionType(IntEnum):
    """影片版本类型，值越大优先级越高"""
    ORIGINAL = 0      # 原版
    CHINESE = 1       # -C 中文字幕
    UNCENSORED = 1    # -U 无码破解
    LEAK = 2          # -leak 流出
    UC_COMBO = 2      # -UC 无码破解+中文
    LTX_U = 3         # -LTX-U LTX模型破解
    LTX_UC = 4        # -LTX-UC LTX模型破解+中文


@dataclass
class VersionInfo:
    """版本信息"""
    version_type: VersionType
    cn_sub: bool          # 中文字幕标记
    leak: bool            # 流出标记
    hack: bool            # 破解/无码标记
    ltx: bool = False     # LTX模型破解标记

    @property
    def priority(self) -> int:
        """返回优先级分数（从配置读取）"""
        conf = config.getInstance()
        if not conf.duplicate_enable_version_check():
            return int(self.version_type)

        if self.version_type == VersionType.LTX_UC:
            return conf.duplicate_priority_ltx_uc()
        elif self.version_type == VersionType.LTX_U:
            return conf.duplicate_priority_ltx_u()
        elif self.version_type == VersionType.UC_COMBO:
            return conf.duplicate_priority_uc()
        elif self.version_type == VersionType.LEAK:
            return conf.duplicate_priority_leak()
        elif self.version_type == VersionType.CHINESE:
            return conf.duplicate_priority_chinese()
        elif self.version_type == VersionType.UNCENSORED:
            return conf.duplicate_priority_uncensored()
        else:
            return conf.duplicate_priority_original()

    def get_version_suffix(self) -> str:
        """
        获取统一的版本标识后缀用于文件命名:
        -LTX-UC / -LTX-U / -C / -U / -UC / -leak / -leak-C / 空字符串
        """
        if self.ltx and self.cn_sub:
            return '-LTX-UC'
        elif self.ltx:
            return '-LTX-U'
        elif self.hack and self.cn_sub:
            return '-UC'
        elif self.hack:
            return '-U'
        elif self.leak and self.cn_sub:
            return '-leak-C'
        elif self.leak:
            return '-leak'
        elif self.cn_sub:
            return '-C'
        return ''


# ========================================================================
# 版本解析函数
# ========================================================================
def parse_version_from_path(movie_path: str, number: str) -> VersionInfo:
    """
    从文件路径解析版本信息，统一识别各种标记并返回 VersionInfo。
    支持识别: -LTX-UC, -LTX-U, -C, -U, -UC, -leak, -L, -LC, -hack, 以及中文关键词。
    """
    cn_sub = False
    leak = False
    hack = False
    ltx = False

    filename = os.path.basename(movie_path)
    filename_lower = filename.lower()

    # 检测中文字幕标记
    if re.search(r'[-_]C(\.\w+$|-\w+)|\d+ch(\.\w+$|-\w+)', movie_path, re.I) \
       or '中文' in movie_path or '字幕' in movie_path \
       or ".chs" in movie_path or '.cht' in movie_path:
        cn_sub = True

    # 检测流出标记
    if '流出' in movie_path or 'uncensored' in movie_path.lower() \
       or 'leak' in movie_path.lower():
        leak = True

    # 检测破解/无码标记 (hack 或 破解)
    if 'hack' in str(movie_path).lower() or '破解' in movie_path:
        hack = True

    if re.search(r'[-_]ltx(?=\.\w+$|[-_]|$)', filename_lower):
        ltx = True
        hack = True

    # -UC 组合标记 (无码破解+中文)
    if re.search(r'[-_]uc(?=\.\w+$|[-_]|$)', filename_lower):
        hack = True
        cn_sub = True

    # -U 单独标记 (无码破解，排除 -UC)
    if re.search(r'[-_]u(?=\.\w+$|[-_]|$)', filename_lower) and \
       not re.search(r'[-_]uc', filename_lower):
        hack = True

    # -LC 组合标记 (流出+中文)
    if re.search(r'[-_]lc(?=\.\w+$|[-_]|$)', filename_lower):
        leak = True
        cn_sub = True

    # -L 单独标记 (流出，排除 -LC)
    if re.search(r'[-_]l(?=\.\w+$|[-_]|$)', filename_lower) and \
       not re.search(r'[-_]lc', filename_lower):
        leak = True

    # 确定版本类型
    if ltx and cn_sub:
        version_type = VersionType.LTX_UC
    elif ltx:
        version_type = VersionType.LTX_U
    elif hack and cn_sub:
        version_type = VersionType.UC_COMBO
    elif leak:
        version_type = VersionType.LEAK
    elif hack:
        version_type = VersionType.UNCENSORED
    elif cn_sub:
        version_type = VersionType.CHINESE
    else:
        version_type = VersionType.ORIGINAL

    return VersionInfo(
        version_type=version_type,
        cn_sub=cn_sub,
        leak=leak,
        hack=hack,
        ltx=ltx,
    )


def normalize_ltx_version_tag(movie_path: str, dry_run: bool = False) -> str:
    """刮削前将 -UC 规范为 -LTX-UC，将单独的 -LTX 规范为 -LTX-U。"""
    path = pathlib.Path(movie_path)
    normalized_stem = re.sub(
        r'(?<!ltx)[-_]uc(?=$|[-_]cd\d+$)', '-LTX-UC', path.stem, flags=re.IGNORECASE
    )
    normalized_stem = re.sub(
        r'[-_]ltx(?=$|[-_]cd\d+$)', '-LTX-U', normalized_stem, flags=re.IGNORECASE
    )
    if normalized_stem == path.stem:
        return str(path)

    target = path.with_name(normalized_stem + path.suffix)
    operations = [(path, target)]
    subtitle_extensions = config.getInstance().sub_rule()
    for sidecar in path.parent.iterdir():
        if not sidecar.is_file() or sidecar.suffix.lower() not in subtitle_extensions:
            continue
        if not sidecar.name.lower().startswith(path.stem.lower() + '.'):
            continue
        sidecar_target = sidecar.with_name(normalized_stem + sidecar.name[len(path.stem):])
        operations.append((sidecar, sidecar_target))

    for _, destination in operations:
        if destination.exists():
            raise FileExistsError(f"Refusing to overwrite existing file: {destination}")

    for source, destination in operations:
        print(f"[+]{'Would rename' if dry_run else 'Rename'}: {source.name} -> {destination.name}")
        if not dry_run:
            source.rename(destination)

    return str(target)


# ========================================================================
# 重复检测和处理函数
# ========================================================================
def _extract_cd_part(filepath: str) -> str:
    """从文件路径中提取 -CDx 分片标识，返回如 '-CD1' 或空字符串"""
    m = re.search(r'[-_]CD\d+', filepath, re.IGNORECASE)
    return m.group(0).upper() if m else ''


def check_existing_videos(output_dir: pathlib.Path, number: str, version_info: VersionInfo,
                          current_movie_path: str = '') -> dict:
    """
    检查输出目录中已存在的同名番号视频。
    遍历目录下所有视频文件，通过 parse_version_from_path 解析版本后比较。
    多分片文件（-CD1/-CD2/...）只与相同分片号的文件比较，不同分片不算重复。
    """
    result = {
        'exists': False,
        'same_version': False,
        'existing_file': None,
        'existing_version': None,
    }

    if not output_dir.exists():
        return result

    current_suffix = version_info.get_version_suffix()
    current_cd_part = _extract_cd_part(current_movie_path)

    video_extensions = config.getInstance().media_type().lower().split(',')
    ext_set = set()
    for ext in video_extensions:
        ext = ext.strip()
        if not ext.startswith('.'):
            ext = '.' + ext
        ext_set.add(ext)

    for existing_file in output_dir.iterdir():
        if not existing_file.is_file():
            continue
        if existing_file.suffix.lower() not in ext_set:
            continue
        stem_lower = existing_file.stem.lower()
        if not stem_lower.startswith(number.lower()):
            continue

        existing_cd_part = _extract_cd_part(existing_file.name)
        if current_cd_part != existing_cd_part:
            continue

        existing_version = parse_version_from_path(str(existing_file), number)
        existing_suffix = existing_version.get_version_suffix()

        if existing_suffix == current_suffix:
            result['exists'] = True
            result['same_version'] = True
            result['existing_file'] = existing_file
            result['existing_version'] = existing_version
            return result

        result['exists'] = True
        result['existing_file'] = existing_file
        result['existing_version'] = existing_version

    return result


def delete_associated_files(video_file: pathlib.Path, number: str, version_suffix: str):
    """删除与视频文件关联的 NFO、图片等文件"""
    dir_path = video_file.parent

    for f in dir_path.glob(f"{number}{version_suffix}*.nfo"):
        f.unlink(missing_ok=True)
        print(f"[+]Deleted associated file: {f.name}")

    for img_suffix in ['.jpg', '.png']:
        for img_type in ['-poster', '-fanart', '-thumb', '']:
            for img_file in dir_path.glob(f"{number}{version_suffix}{img_type}{img_suffix}"):
                img_file.unlink(missing_ok=True)
                print(f"[+]Deleted associated file: {img_file.name}")
        # 同时清理标准命名的图片 (fanart.jpg, poster.jpg, thumb.jpg)
        for std_name in ['fanart', 'poster', 'thumb']:
            std_file = dir_path / f"{std_name}{img_suffix}"
            if std_file.is_file():
                std_file.unlink(missing_ok=True)
                print(f"[+]Deleted associated file: {std_file.name}")


def _get_file_time(filepath) -> float:
    """获取文件修改时间用于比较"""
    return os.stat(filepath).st_mtime


def handle_duplicate_video(
    movie_path: str,
    output_dir: pathlib.Path,
    number: str,
    version_info: VersionInfo
) -> Tuple[bool, str]:
    """
    处理重复视频：相同版本按时间比较，不同版本按优先级处理。
    """
    check_result = check_existing_videos(output_dir, number, version_info, movie_path)

    if not check_result['exists']:
        return True, "No existing video found"

    existing_file = check_result['existing_file']
    existing_version = check_result['existing_version']
    current_suffix = version_info.get_version_suffix()
    existing_suffix = existing_version.get_version_suffix()

    if check_result['same_version']:
        new_file_time = _get_file_time(movie_path)
        old_file_time = _get_file_time(str(existing_file))

        if new_file_time > old_file_time:
            print(f"[!]Found duplicate version with older timestamp, replacing...")
            existing_file.unlink()
            print(f"[+]Deleted older file: {existing_file.name}")
            delete_associated_files(existing_file, number, existing_suffix)
            return True, f"Replaced older version with newer file"

        return False, f"Skipped: existing file has newer timestamp"

    current_priority = version_info.priority
    existing_priority = existing_version.priority

    if current_priority == existing_priority:
        return True, f"Coexisting: different version in same priority group (current: {current_suffix or 'original'}, existing: {existing_suffix or 'original'})"

    if current_priority > existing_priority:
        print(f"[!]Found lower priority version ({existing_suffix or 'original'}), replacing with higher priority ({current_suffix or 'original'})...")
        existing_file.unlink()
        print(f"[+]Deleted lower priority file: {existing_file.name}")
        delete_associated_files(existing_file, number, existing_suffix)
        return True, f"Replaced lower priority version ({existing_suffix or 'original'}) with higher priority ({current_suffix or 'original'})"

    return False, f"Skipped: existing version ({existing_suffix or 'original'}) has higher priority than current ({current_suffix or 'original'})"


# from WebCrawler import get_data_from_json

def escape_path(path, escape_literals: str):  # Remove escape literals
    backslash = '\\'
    for literal in escape_literals:
        path = path.replace(backslash + literal, '')
    return path


def moveFailedFolder(filepath):
    conf = config.getInstance()
    failed_folder = conf.failed_folder()
    link_mode = conf.link_mode()
    # 模式3或软连接，改为维护一个失败列表，启动扫描时加载用于排除该路径，以免反复处理
    # 原先的创建软连接到失败目录，并不直观，不方便找到失败文件位置，不如直接记录该文件路径
    if conf.main_mode() == 3 or link_mode:
        ftxt = os.path.abspath(os.path.join(failed_folder, 'failed_list.txt'))
        print("[-]Add to Failed List file, see '%s'" % ftxt)
        with open(ftxt, 'a', encoding='utf-8') as flt:
            flt.write(f'{filepath}\n')
    elif conf.failed_move() and not link_mode:
        failed_name = os.path.join(failed_folder, os.path.basename(filepath))
        mtxt = os.path.abspath(os.path.join(failed_folder, 'where_was_i_before_being_moved.txt'))
        print("'[-]Move to Failed output folder, see '%s'" % mtxt)
        with open(mtxt, 'a', encoding='utf-8') as wwibbmt:
            tmstr = datetime.now().strftime("%Y-%m-%d %H:%M")
            wwibbmt.write(f'{tmstr} FROM[{filepath}]TO[{failed_name}]\n')
        try:
            if os.path.exists(failed_name):
                print('[-]File Exists while moving to FailedFolder')
                return
            shutil.move(filepath, failed_name)
        except:
            print('[-]File Moving to FailedFolder unsuccessful!')


def get_info(json_data):  # 返回json里的数据
    title = json_data.get('title')
    studio = json_data.get('studio')
    year = json_data.get('year')
    outline = json_data.get('outline')
    runtime = json_data.get('runtime')
    director = json_data.get('director')
    actor_photo = json_data.get('actor_photo', {})
    release = json_data.get('release')
    number = json_data.get('number')
    cover = json_data.get('cover')
    trailer = json_data.get('trailer')
    website = json_data.get('website')
    series = json_data.get('series')
    label = json_data.get('label', "")
    return title, studio, year, outline, runtime, director, actor_photo, release, number, cover, trailer, website, series, label


def small_cover_check(path, filename, cover_small, movie_path, json_headers=None):
    full_filepath = Path(path) / filename
    if config.getInstance().download_only_missing_images() and is_valid_image_file(full_filepath):
        return
    headers = json_headers['headers'] if json_headers is not None else None
    result = download_file_with_filename(cover_small, filename, path, movie_path, headers)
    if result != 'failed' and is_valid_image_file(full_filepath):
        print('[+]Image Downloaded! ' + full_filepath.name)


def _match_dir_entry(parent, name):
    """在parent目录中查找与name匹配的条目，先字节精确匹配，再按NFC/NFD规范化形式匹配。
    返回磁盘上实际存在的名字，找不到返回None。"""
    try:
        entries = os.listdir(parent)
    except OSError:
        return None
    if name in entries:
        return name
    nfc = unicodedata.normalize('NFC', name)
    nfd = unicodedata.normalize('NFD', name)
    nfd_hit = None
    for entry in entries:
        if entry == nfc:
            return entry
        if entry == nfd and nfd_hit is None:
            nfd_hit = entry
    return nfd_hit


def resolve_on_disk_path(path):
    """将路径中的每一级解析为磁盘上实际存在的字节形式。

    SMB等网络文件系统把NFC/NFD Unicode形式当作不同名字：字节精确查找会错过
    已存在的另一种规范化形式，而重新创建它又因服务器将两种形式视作同名而冲突
    (EEXIST)，导致其下的目录永远无法创建(ENOENT)。且macOS smbfs客户端的stat缓存
    使exists/isdir的结果随缓存冷热而波动，因此这里只以listdir返回的真实字节
    形式为准逐级比对：已存在的层级沿用磁盘上的实际字节形式；不存在的层级规范化
    为NFD(macOS网络卷的惯例形式)，使后续创建和使用保持一致。
    """
    if not path or path.isascii():
        return path
    parts = pathlib.PurePath(os.path.normpath(path)).parts
    if os.path.isabs(path):
        current, components = parts[0], parts[1:]
    else:
        current, components = '.', parts
    missing = False
    for comp in components:
        if comp in ('', '.'):
            continue
        # ASCII没有规范化歧义，磁盘形式即输入形式，无需扫描
        if comp.isascii() and not missing:
            current = os.path.join(current, comp)
            continue
        if missing:
            current = os.path.join(current, unicodedata.normalize('NFD', comp))
            continue
        actual = _match_dir_entry(current, comp)
        if actual is not None:
            current = os.path.join(current, actual)
        else:
            current = os.path.join(current, unicodedata.normalize('NFD', comp))
            missing = True
    return current


def _makedirs_with_retry(path, attempts=3):
    for attempt in range(attempts):
        try:
            os.makedirs(path, exist_ok=True)
            return
        except OSError as err:
            if attempt + 1 >= attempts:
                raise
            print(f"[!]Create folder failed, retrying ({attempt + 1}/{attempts - 1}): {err}")
            time.sleep(0.2 * (attempt + 1))


def create_folder(json_data):  # 创建文件夹
    title, studio, year, outline, runtime, director, actor_photo, release, number, cover, trailer, website, series, label = get_info(
        json_data)
    conf = config.getInstance()
    success_folder = conf.success_folder()
    actor = json_data.get('actor')
    location_rule = eval(conf.location_rule(), json_data)
    if 'actor' in conf.location_rule() and len(actor) > 100:
        print(conf.location_rule())
        location_rule = eval(conf.location_rule().replace("actor", "'多人作品'"), json_data)
    maxlen = conf.max_title_len()
    if 'title' in conf.location_rule() and len(title) > maxlen:
        shorttitle = title[0:maxlen]
        location_rule = location_rule.replace(title, shorttitle)
    # 当演员为空时，location_rule被计算为'/number'绝对路径，导致路径连接忽略第一个路径参数，因此添加./使其始终为相对路径
    path = os.path.join(success_folder, f'./{location_rule.strip()}')
    path = escape_path(path, conf.escape_literals())
    try:
        path = resolve_on_disk_path(path)
        _makedirs_with_retry(path)
    except OSError:
        path = success_folder + '/' + location_rule.replace('/[' + number + ')-' + title, "/number")
        path = escape_path(path, conf.escape_literals())
        try:
            path = resolve_on_disk_path(path)
            _makedirs_with_retry(path)
        except OSError as err:
            print(f"[-]Fatal error! Can not make folder '{path}': {err}")
            raise

    return os.path.normpath(path)


# =====================资源下载部分===========================

# path = examle:photo , video.in the Project Folder!
def download_file_with_filename(url, filename, path, filepath, json_headers=None):
    conf = config.getInstance()
    configProxy = conf.proxy()

    for i in range(configProxy.retry):
        try:
            if not os.path.exists(path):
                try:
                    os.makedirs(path)
                except:
                    print(f"[-]Fatal error! Can not make folder '{path}'")
                    os._exit(0)
            response = get_html(url=url, return_type='object', json_headers=json_headers)
            if response is None or not getattr(response, 'ok', False):
                status = getattr(response, 'status_code', 'N/A')
                print(f'[-]Download HTTP status {status}, retrying...')
                continue
            content = response.content
            if not content:
                print('[-]Downloaded file is empty, retrying...')
                continue
            if filename.lower().endswith(('.jpg', '.jpeg', '.png', '.gif', '.bmp', '.webp')) \
                    and not is_valid_image_bytes(content):
                content_type = getattr(response, 'headers', {}).get('Content-Type', 'unknown')
                print(f'[-]Downloaded content is not a valid image ({content_type}), retrying...')
                continue
            with open(os.path.join(path, filename), "wb") as code:
                code.write(content)
            return
        except requests.exceptions.ProxyError:
            i += 1
            print('[-]Image Download : Proxy error ' + str(i) + '/' + str(configProxy.retry))
        except Exception as e:
            print('[-]Image Download :Error', e)
    print('[-]Connect Failed! Please check your Proxy or Network!')
    moveFailedFolder(filepath)
    return 'failed'


def trailer_download(trailer, version_suffix, number, path, filepath):
    trailer_name = f"{number}{version_suffix}-trailer.mp4"
    if download_file_with_filename(trailer, trailer_name, path, filepath) == 'failed':
        return
    configProxy = config.getInstance().proxy()
    trailer_fullpath = os.path.join(path, trailer_name)
    for i in range(configProxy.retry):
        if file_not_exist_or_empty(trailer_fullpath):
            print('[!]Video Download Failed! Trying again. [{}/3]', i + 1)
            download_file_with_filename(trailer, trailer_name, path, filepath)
            continue
        else:
            break
    if file_not_exist_or_empty(trailer_fullpath):
        return
    print('[+]Video Downloaded!', trailer_fullpath)


def actor_photo_download(actors, save_dir, number):
    if not isinstance(actors, dict) or not len(actors) or not len(save_dir):
        return
    save_dir = Path(save_dir)
    if not save_dir.is_dir():
        return
    conf = config.getInstance()
    actors_dir = save_dir / '.actors'
    download_only_missing_images = conf.download_only_missing_images()
    dn_list = []
    for actor_name, url in actors.items():
        res = re.match(r'^http.*(\.\w+)$', url, re.A)
        if not res:
            continue
        ext = res.group(1)
        pic_fullpath = actors_dir / f'{actor_name}{ext}'
        if download_only_missing_images and is_valid_image_file(pic_fullpath):
            continue
        dn_list.append((url, pic_fullpath))
    if not len(dn_list):
        return
    parallel = min(len(dn_list), conf.extrafanart_thread_pool_download())
    if parallel > 100:
        print('[!]Warrning: Parallel download thread too large may cause website ban IP!')
    result = parallel_download_files(dn_list, parallel)
    failed = 0
    for i, r in enumerate(result):
        if not r:
            failed += 1
            print(f"[-]Actor photo '{dn_list[i][0]}' to '{dn_list[i][1]}' download failed!")
    if failed:  # 非致命错误，电影不移入失败文件夹，将来可以用模式3补齐
        print(
            f"[-]Failed downloaded {failed}/{len(result)} actor photo for [{number}] to '{actors_dir}', you may retry run mode 3 later.")
    else:
        print(f"[+]Successfully downloaded {len(result)} actor photo.")


# 剧照下载成功，否则移动到failed
def extrafanart_download(data, path, number, filepath, json_data=None):
    if config.getInstance().extrafanart_thread_pool_download():
        return extrafanart_download_threadpool(data, path, number, json_data)
    extrafanart_download_one_by_one(data, path, filepath, json_data)


def extrafanart_download_one_by_one(data, path, filepath, json_data=None):
    tm_start = time.perf_counter()
    j = 1
    conf = config.getInstance()
    path = os.path.join(path, conf.get_extrafanart())
    download_only_missing_images = conf.download_only_missing_images()
    for url in data:
        jpg_filename = f'extrafanart-{j}.jpg'
        jpg_fullpath = os.path.join(path, jpg_filename)
        if download_only_missing_images and is_valid_image_file(jpg_fullpath):
            continue
        if download_file_with_filename(url, jpg_filename, path, filepath, json_data) == 'failed':
            return
        if not is_valid_image_file(jpg_fullpath):
            return
        print('[+]Image Downloaded!', Path(jpg_fullpath).name)
        j += 1
    if conf.debug():
        print(f'[!]Extrafanart download one by one mode runtime {time.perf_counter() - tm_start:.3f}s')


def extrafanart_download_threadpool(url_list, save_dir, number, json_data=None):
    tm_start = time.perf_counter()
    conf = config.getInstance()
    extrafanart_dir = Path(save_dir) / conf.get_extrafanart()
    download_only_missing_images = conf.download_only_missing_images()
    dn_list = []
    for i, url in enumerate(url_list, start=1):
        jpg_fullpath = extrafanart_dir / f'extrafanart-{i}.jpg'
        if download_only_missing_images and is_valid_image_file(jpg_fullpath):
            continue
        dn_list.append((url, jpg_fullpath))
    if not len(dn_list):
        return
    parallel = min(len(dn_list), conf.extrafanart_thread_pool_download())
    if parallel > 100:
        print('[!]Warrning: Parallel download thread too large may cause website ban IP!')
    result = parallel_download_files(dn_list, parallel, json_data)
    failed = 0
    for i, r in enumerate(result, start=1):
        if not r:
            failed += 1
            print(f'[-]Extrafanart {i} for [{number}] download failed!')
    if failed:  # 非致命错误，电影不移入失败文件夹，将来可以用模式3补齐
        print(
            f"[-]Failed downloaded {failed}/{len(result)} extrafanart images for [{number}] to '{extrafanart_dir}', you may retry run mode 3 later.")
    else:
        print(f"[+]Successfully downloaded {len(result)} extrafanarts.")
    if conf.debug():
        print(f'[!]Extrafanart download ThreadPool mode runtime {time.perf_counter() - tm_start:.3f}s')


def image_ext(url):
    try:
        ext = os.path.splitext(url)[-1]
        if ext in {'.jpg', '.jpge', '.bmp', '.png', '.gif'}:
            return ext
        return ".jpg"
    except:
        return ".jpg"


# 封面是否下载成功，否则移动到failed
def image_download(cover, fanart_path, thumb_path, path, filepath, json_headers=None):
    full_filepath = os.path.join(path, thumb_path)
    conf = config.getInstance()
    if conf.download_only_missing_images() and is_valid_image_file(full_filepath):
        return True

    headers = json_headers['headers'] if json_headers is not None else None
    if download_file_with_filename(cover, thumb_path, path, filepath, headers) == 'failed':
        return False
    if not is_valid_image_file(full_filepath):
        return False

    print('[+]Image Downloaded!', Path(full_filepath).name)
    if not conf.jellyfin():
        shutil.copyfile(full_filepath, os.path.join(path, fanart_path))
    return True


def print_files(path, version_suffix, naming_rule, part, cn_sub, json_data, filepath, tag, actor_list, leak,
                uncensored, hack, _4k, fanart_path, poster_path, thumb_path, iso):
    title, studio, year, outline, runtime, director, actor_photo, release, number, cover, trailer, website, series, label = get_info(
        json_data)
    if config.getInstance().main_mode() == 3:
        nfo_path = str(Path(filepath).with_suffix('.nfo'))
    else:
        nfo_path = os.path.join(path, f"{number}{version_suffix}.nfo")
    try:
        if not os.path.exists(path):
            try:
                os.makedirs(path)
            except:
                print(f"[-]Fatal error! can not make folder '{path}'")
                os._exit(0)

        old_nfo = None
        try:
            if os.path.isfile(nfo_path):
                old_nfo = etree.parse(nfo_path)
        except:
            pass
        # KODI内查看影片信息时找不到number，配置naming_rule=number+'#'+title虽可解决
        # 但使得标题太长，放入时常为空的outline内会更适合，软件给outline留出的显示版面也较大
        if not outline:
            pass
        elif json_data['source'] == 'pissplay':
            outline = f"{outline}"
        else:
            outline = f"{number}#{outline}"
        with open(nfo_path, "wt", encoding='UTF-8') as code:
            print('<?xml version="1.0" encoding="UTF-8" ?>', file=code)
            print("<movie>", file=code)
            if not config.getInstance().jellyfin():
                print("  <title><![CDATA[" + naming_rule + "]]></title>", file=code)
                print("  <originaltitle><![CDATA[" + json_data['original_naming_rule'] + "]]></originaltitle>",
                      file=code)
                print("  <sorttitle><![CDATA[" + naming_rule + "]]></sorttitle>", file=code)
            else:
                print("  <title>" + naming_rule + "</title>", file=code)
                print("  <originaltitle>" + json_data['original_naming_rule'] + "</originaltitle>", file=code)
                print("  <sorttitle>" + naming_rule + "</sorttitle>", file=code)
            print("  <customrating>JP-18+</customrating>", file=code)
            print("  <mpaa>JP-18+</mpaa>", file=code)
            try:
                print("  <set>" + series + "</set>", file=code)
            except:
                print("  <set></set>", file=code)
            print("  <studio>" + studio + "</studio>", file=code)
            print("  <year>" + year + "</year>", file=code)
            if not config.getInstance().jellyfin():
                print("  <outline><![CDATA[" + outline + "]]></outline>", file=code)
                print("  <plot><![CDATA[" + outline + "]]></plot>", file=code)
            else:
                print("  <outline>" + outline + "</outline>", file=code)
                print("  <plot>" + outline + "</plot>", file=code)
            print("  <runtime>" + str(runtime).replace(" ", "") + "</runtime>", file=code)
            print("  <director>" + director + "</director>", file=code)
            print("  <poster>" + poster_path + "</poster>", file=code)
            print("  <thumb>" + thumb_path + "</thumb>", file=code)
            if not config.getInstance().jellyfin():  # jellyfin 不需要保存fanart
                print("  <fanart>" + fanart_path + "</fanart>", file=code)
            try:
                for key in actor_list:
                    print("  <actor>", file=code)
                    print("    <name>" + key + "</name>", file=code)
                    try:
                        print("    <thumb>" + actor_photo.get(str(key)) + "</thumb>", file=code)
                    except:
                        pass
                    print("  </actor>", file=code)
            except:
                pass
            print("  <maker>" + studio + "</maker>", file=code)
            print("  <label>" + label + "</label>", file=code)

            jellyfin = config.getInstance().jellyfin()
            if not jellyfin:
                if config.getInstance().actor_only_tag():
                    for key in actor_list:
                        try:
                            print("  <tag>" + key + "</tag>", file=code)
                        except:
                            pass
                else:
                    if cn_sub:
                        print("  <tag>中文字幕</tag>", file=code)
                    if leak:
                        print("  <tag>流出</tag>", file=code)
                    if uncensored:
                        print("  <tag>无码</tag>", file=code)
                    if hack:
                        print("  <tag>破解</tag>", file=code)
                    if _4k:
                        print("  <tag>4k</tag>", file=code)
                    if iso:
                        print("  <tag>原盘</tag>", file=code)
                    for i in tag:
                        print("  <tag>" + i + "</tag>", file=code)
            if cn_sub:
                print("  <genre>中文字幕</genre>", file=code)
            if leak:
                print("  <genre>无码流出</genre>", file=code)
            if uncensored:
                print("  <genre>无码</genre>", file=code)
            if hack:
                print("  <genre>破解</genre>", file=code)
            if _4k:
                print("  <genre>4k</genre>", file=code)
            try:
                for i in tag:
                    print("  <genre>" + i + "</genre>", file=code)
            except:
                pass
            print("  <num>" + number + "</num>", file=code)
            print("  <premiered>" + release + "</premiered>", file=code)
            print("  <releasedate>" + release + "</releasedate>", file=code)
            print("  <release>" + release + "</release>", file=code)
            if old_nfo:
                try:
                    xur = old_nfo.xpath('//userrating/text()')[0]
                    if isinstance(xur, str) and re.match(r'\d+\.\d+|\d+', xur.strip()):
                        print(f"  <userrating>{xur.strip()}</userrating>", file=code)
                except:
                    pass
            try:
                f_rating = json_data.get('userrating')
                uc = json_data.get('uservotes')
                print(f"""  <rating>{round(f_rating * 2.0, 1)}</rating>
  <criticrating>{round(f_rating * 20.0, 1)}</criticrating>
  <ratings>
    <rating name="javdb" max="5" default="true">
      <value>{f_rating}</value>
      <votes>{uc}</votes>
    </rating>
  </ratings>""", file=code)
            except:
                if old_nfo:
                    try:
                        for rtag in ('rating', 'criticrating'):
                            xur = old_nfo.xpath(f'//{rtag}/text()')[0]
                            if isinstance(xur, str) and re.match(r'\d+\.\d+|\d+', xur.strip()):
                                print(f"  <{rtag}>{xur.strip()}</{rtag}>", file=code)
                        f_rating = old_nfo.xpath(f"//ratings/rating[@name='javdb']/value/text()")[0]
                        uc = old_nfo.xpath(f"//ratings/rating[@name='javdb']/votes/text()")[0]
                        print(f"""  <ratings>
    <rating name="javdb" max="5" default="true">
      <value>{f_rating}</value>
      <votes>{uc}</votes>
    </rating>
  </ratings>""", file=code)
                    except:
                        pass
            print("  <cover>" + cover + "</cover>", file=code)
            if config.getInstance().is_trailer():
                print("  <trailer>" + trailer + "</trailer>", file=code)
            print("  <website>" + website + "</website>", file=code)
            print("</movie>", file=code)
            print("[+]Wrote!            " + nfo_path)
    except IOError as e:
        print("[-]Write Failed!")
        print("[-]", e)
        moveFailedFolder(filepath)
        return
    except Exception as e1:
        print("[-]Write Failed!")
        print("[-]", e1)
        moveFailedFolder(filepath)
        return


def add_mark(poster_path, thumb_path, cn_sub, leak, uncensored, hack, _4k, iso) -> None:
    """
    add watermark on poster or thumb for describe extra properties 给海报和缩略图加属性水印

    :poster_path 海报位置
    :thumb_path 缩略图位置
    :cn_sub: 中文字幕 可选值：1,"1" 或其他值
    :uncensored 无码 可选值：1,"1" 或其他值
    :hack 破解 可选值：1,"1" 或其他值
    :_4k Bool
    """
    mark_type = ''
    if cn_sub:
        mark_type += ',字幕'
    if leak:
        mark_type += ',无码流出'
    if uncensored:
        mark_type += ',无码'
    if hack:
        mark_type += ',破解'
    if _4k:
        mark_type += ',4k'
    if iso:
        mark_type += ',iso'
    if mark_type == '':
        return
    add_mark_thread(thumb_path, cn_sub, leak, uncensored, hack, _4k, iso)
    add_mark_thread(poster_path, cn_sub, leak, uncensored, hack, _4k, iso)
    print('[+]Add Mark:         ' + mark_type.strip(','))


def add_mark_thread(pic_path, cn_sub, leak, uncensored, hack, _4k, iso):
    size = 9
    img_pic = Image.open(pic_path)
    # 获取自定义位置，取余配合pos达到顺时针添加的效果
    # 左上 0, 右上 1, 右下 2， 左下 3
    count = config.getInstance().watermark_type()
    if cn_sub and not leak and not hack:
        add_to_pic(pic_path, img_pic, size, count, 1)  # 添加
        count = (count + 1) % 4
    if leak:
        add_to_pic(pic_path, img_pic, size, count, 2)
        count = (count + 1) % 4
    if uncensored:
        add_to_pic(pic_path, img_pic, size, count, 3)
        count = (count + 1) % 4
    if hack and cn_sub:
        add_to_pic(pic_path, img_pic, size, count, 4)
        count = (count + 1) % 4
    elif hack:
        add_to_pic(pic_path, img_pic, size, count, 7)
        count = (count + 1) % 4
    if _4k:
        add_to_pic(pic_path, img_pic, size, count, 5)
        count = (count + 1) % 4
    if iso:
        add_to_pic(pic_path, img_pic, size, count, 6)
    img_pic.close()


def add_to_pic(pic_path, img_pic, size, count, mode):
    mark_pic_path = ''
    pngpath = ''
    if mode == 1:
        pngpath = "img/SUB.png"
    elif mode == 2:
        pngpath = "img/LEAK.png"
    elif mode == 3:
        pngpath = "img/UNCENSORED.png"
    elif mode == 4:
        pngpath = "img/UC.png"
        if not os.path.isfile(os.path.join(os.path.dirname(os.path.realpath(__file__)), pngpath)):
            pngpath = "img/HACK.png"
    elif mode == 5:
        pngpath = "img/4K.png"
    elif mode == 6:
        pngpath = "img/ISO.png"
    elif mode == 7:
        pngpath = "img/UMR.png"
    else:
        print('[-]Error: watermark image param mode invalid!')
        return
    # 先找pyinstaller打包的图片
    if hasattr(sys, '_MEIPASS') and os.path.isfile(os.path.join(getattr(sys, '_MEIPASS'), pngpath)):
        mark_pic_path = os.path.join(getattr(sys, '_MEIPASS'), pngpath)
    # 再找py脚本所在路径的图片
    elif os.path.isfile(os.path.join(os.path.dirname(os.path.realpath(__file__)), pngpath)):
        mark_pic_path = os.path.join(os.path.dirname(os.path.realpath(__file__)), pngpath)
    # 如果没有本地图片才通过网络下载
    else:
        mark_pic_path = BytesIO(
            get_html("https://raw.githubusercontent.com/yoshiko2/AV_Data_Capture/master/" + pngpath,
                     return_type="content"))
    img_subt = Image.open(mark_pic_path)
    scroll_high = int(img_pic.height / size)
    scroll_wide = int(scroll_high * img_subt.width / img_subt.height)
    img_subt = img_subt.resize((scroll_wide, scroll_high), Image.Resampling.LANCZOS)
    r, g, b, a = img_subt.split()  # 获取颜色通道，保持png的透明性
    # 封面四个角的位置
    pos = [
        {'x': 0, 'y': 0},
        {'x': img_pic.width - scroll_wide, 'y': 0},
        {'x': img_pic.width - scroll_wide, 'y': img_pic.height - scroll_high},
        {'x': 0, 'y': img_pic.height - scroll_high},
    ]
    img_pic.paste(img_subt, (pos[count]['x'], pos[count]['y']), mask=a)
    if Path(pic_path).suffix.lower() in ('.jpg', '.jpeg'):
        encoded = BytesIO()
        if img_pic.mode == 'RGB':
            img_pic.save(encoded, format='JPEG', quality=95)
        else:
            converted = img_pic.convert('RGB')
            converted.save(encoded, format='JPEG', quality=95)
            converted.close()
        with open(pic_path, 'wb') as output_file:
            output_file.write(encoded.getvalue())
    else:
        img_pic.save(pic_path, quality=95)


# ========================结束=================================


def paste_file_to_folder(filepath, path, multi_part, number, part, version_suffix):
    filepath_obj = pathlib.Path(filepath)
    houzhui = filepath_obj.suffix
    try:
        targetpath = os.path.join(path, f"{number}{version_suffix}{houzhui}")
        # 任何情况下都不要覆盖，以免遭遇数据源或者引擎错误导致所有文件得到同一个number，逐一
        # 同名覆盖致使全部文件损失且不可追回的最坏情况
        if os.path.exists(targetpath):
            raise FileExistsError('File Exists on destination path, we will never overwriting.')
        link_mode = config.getInstance().link_mode()
        # 如果link_mode 1: 建立软链接 2: 硬链接优先、无法建立硬链接再尝试软链接。
        # 移除原先soft_link=2的功能代码，因默认记录日志，已经可追溯文件来源
        create_softlink = False
        if link_mode not in (1, 2):
            shutil.move(filepath, targetpath)
        elif link_mode == 2:
            # 跨卷或跨盘符无法建立硬链接导致异常，回落到建立软链接
            try:
                os.link(filepath, targetpath, follow_symlinks=False)
            except:
                create_softlink = True
        if link_mode == 1 or create_softlink:
            # 先尝试采用相对路径，以便网络访问时能正确打开视频，失败则可能是因为跨盘符等原因无法支持
            # 相对路径径，改用绝对路径方式尝试建立软链接
            try:
                filerelpath = os.path.relpath(filepath, path)
                os.symlink(filerelpath, targetpath)
            except:
                os.symlink(str(filepath_obj.resolve()), targetpath)
        return

    except FileExistsError as fee:
        print(f'[-]FileExistsError: {fee}')
        moveFailedFolder(filepath)
        return
    except PermissionError:
        print('[-]Error! Please run as administrator!')
        return
    except OSError as oserr:
        print(f'[-]OS Error errno {oserr.errno}')
        return


def paste_file_to_folder_mode2(filepath, path, multi_part, number, part, version_suffix):
    if multi_part == 1:
        number += part
    filepath_obj = pathlib.Path(filepath)
    houzhui = filepath_obj.suffix

    targetpath = os.path.join(path, f"{number}{part}{version_suffix}{houzhui}")
    if os.path.exists(targetpath):
        raise FileExistsError('File Exists on destination path, we will never overwriting.')
    try:
        link_mode = config.getInstance().link_mode()
        create_softlink = False
        if link_mode not in (1, 2):
            shutil.move(filepath, targetpath)
            print("[!]Move =>          ", path)
            return
        elif link_mode == 2:
            try:
                os.link(filepath, targetpath, follow_symlinks=False)
            except:
                create_softlink = True
        if link_mode == 1 or create_softlink:
            try:
                filerelpath = os.path.relpath(filepath, path)
                os.symlink(filerelpath, targetpath)
            except:
                os.symlink(str(filepath_obj.resolve()), targetpath)
        print("[!]Link =>          ", path)
    except FileExistsError as fee:
        print(f'[-]FileExistsError: {fee}')
    except PermissionError:
        print('[-]Error! Please run as administrator!')
    except OSError as oserr:
        print(f'[-]OS Error errno  {oserr.errno}')


def linkImage(path, number, part, version_suffix, ext):
    """
    首先尝试为图片建立符合Jellyfin封面图文件名规则的硬连接以节省磁盘空间
    如果目标目录无法建立硬链接则将图片复制一份成为常规文件
    常规文件日期已经存在时，若修改日期比源文件更旧，则将被新的覆盖，否则忽略
    """
    if not all(len(v) for v in (path, number, part, ext)):
        return
    covers = ("-fanart", "-poster", "-thumb")
    normal_prefix = f"{number}{version_suffix}"
    multi_prefix = f"{number}{part}{version_suffix}"
    normal_pathes = (Path(path) / f"{normal_prefix}{c}{ext}" for c in covers)
    multi_pathes = (Path(path) / f"{multi_prefix}{c}{ext}" for c in covers)
    for normal_path, multi_path in zip(normal_pathes, multi_pathes):
        if not normal_path.is_file():
            continue
        mkLink = False
        if not multi_path.exists():
            mkLink = True
        elif multi_path.is_file():
            if multi_path.stat().st_nlink > 1:
                continue
            elif normal_path.stat().st_mtime <= multi_path.stat().st_mtime:
                continue
            mkLink = True
            multi_path.unlink(missing_ok=True)
        if not mkLink:
            continue
        try:
            os.link(str(normal_path), str(multi_path), follow_symlinks=False)
        except:
            shutil.copyfile(str(normal_path), str(multi_path))


def debug_print(data: json):
    try:
        print("[+] ------- DEBUG INFO -------")
        for i, v in data.items():
            if i == 'outline':
                print('[+]  -', "%-19s" % i, ':', len(v), 'characters')
                continue
            if i == 'actor_photo' or i == 'year':
                continue
            if i == 'extrafanart':
                print('[+]  -', "%-19s" % i, ':', len(v), 'links')
                continue
            print(f'[+]  - {i:<{cn_space(i, 19)}} : {v}')

        print("[+] ------- DEBUG INFO -------")
    except:
        pass


def core_main_no_net_op(movie_path, number):
    conf = config.getInstance()
    part = ''
    _4k = False
    iso = False
    imagecut = 1
    multi = False
    path = str(Path(movie_path).parent)

    version_info = parse_version_from_path(movie_path, number)
    cn_sub = version_info.cn_sub
    leak = version_info.leak
    hack = version_info.hack
    version_suffix = version_info.get_version_suffix()

    movie_filename = os.path.basename(movie_path)

    if re.search(r'[-_]CD\d+', movie_filename, re.IGNORECASE):
        part = re.findall(r'[-_]CD\d+', movie_filename, re.IGNORECASE)[0].upper()
        multi = True

    uncensored = True if is_uncensored(number) else 0

    if hack:
        uncensored = False

    if '4k'.upper() in str(movie_filename).upper() or '4k' in movie_filename:
        _4k = True

    if '.iso'.upper() in str(movie_filename).upper() or '.iso' in movie_filename:
        iso = True

    prestr = f"{number}{version_suffix}{part}"

    full_nfo = Path(path) / f"{prestr}.nfo"
    if full_nfo.is_file():
        if not hack and full_nfo.read_text(encoding='utf-8').find(r'<tag>无码</tag>') >= 0:
            uncensored = True
        try:
            nfo_xml = etree.parse(full_nfo)
            nfo_fanart_path = nfo_xml.xpath('//fanart/text()')[0]
            ext = Path(nfo_fanart_path).suffix
        except:
            return
    else:
        return
    fanart_path = f"{prestr}-fanart{ext}"
    poster_path = f"{prestr}-poster{ext}"
    thumb_path = f"{prestr}-thumb{ext}"
    full_fanart_path = os.path.join(path, fanart_path)
    full_poster_path = os.path.join(path, poster_path)
    full_thumb_path = os.path.join(path, thumb_path)

    if not all(os.path.isfile(f) for f in (full_fanart_path, full_thumb_path)):
        return

    cutImage(imagecut, path, fanart_path, poster_path, bool(conf.face_uncensored_only() and not uncensored))
    if conf.is_watermark():
        add_mark(full_poster_path, full_thumb_path, cn_sub, leak, uncensored, hack, _4k, iso)

    if multi and conf.jellyfin_multi_part_fanart():
        linkImage(path, number, part, version_suffix, ext)


def move_subtitles(filepath, path, multi_part, number, part, version_suffix) -> bool:
    filepath_obj = pathlib.Path(filepath)
    link_mode = config.getInstance().link_mode()
    sub_res = config.getInstance().sub_rule()
    result = False
    for subfile in filepath_obj.parent.glob('**/*'):
        if subfile.is_file() and subfile.suffix.lower() in sub_res:
            if multi_part and part.lower() not in subfile.name.lower():
                continue
            if filepath_obj.stem.split('.')[0].lower() != subfile.stem.split('.')[0].lower():
                continue
            sub_targetpath = Path(path) / f"{number}{version_suffix}{''.join(subfile.suffixes)}"
            if link_mode not in (1, 2):
                shutil.move(str(subfile), str(sub_targetpath))
                print(f"[+]Sub Moved!        {sub_targetpath.name}")
                result = True
            else:
                shutil.copyfile(str(subfile), str(sub_targetpath))
                print(f"[+]Sub Copied!       {sub_targetpath.name}")
                result = True
            if result:
                break
    return result


def core_main(movie_path, number_th, oCC, specified_source=None, specified_url=None):
    conf = config.getInstance()
    multi_part = False
    part = ''
    _4k = False
    iso = False
    number = number_th

    # 统一解析版本信息
    version_info = parse_version_from_path(movie_path, number)
    cn_sub = version_info.cn_sub
    leak = version_info.leak
    hack = version_info.hack
    version_suffix = version_info.get_version_suffix()

    movie_filename = os.path.basename(movie_path)

    if re.search(r'[-_]CD\d+', movie_filename, re.IGNORECASE):
        multi_part = True
        part = re.findall(r'[-_]CD\d+', movie_filename, re.IGNORECASE)[0].upper()

    uncensored = True if is_uncensored(number) else 0

    if hack:
        uncensored = False

    if '4k'.upper() in str(movie_filename).upper() or '4k' in movie_filename:
        _4k = True

    if '.iso'.upper() in str(movie_filename).upper() or '.iso' in movie_filename:
        iso = True

    # 检查输出目录是否已存在 nfo 和 poster，如果存在则跳过刮削
    success_folder = Path(conf.success_folder())
    possible_output_dirs = []
    if success_folder.exists():
        possible_output_dirs.append(success_folder / number)
        for subdir in success_folder.glob('*'):
            if subdir.is_dir():
                possible_output_dirs.append(subdir / number)

    for output_dir in possible_output_dirs:
        if output_dir.exists():
            should_continue, action_msg = handle_duplicate_video(
                movie_path, output_dir, number, version_info
            )

            if not should_continue:
                print(f"[!] {action_msg}")
                print("[*]======================================================")
                return

            print(f"[+] {action_msg}")

            nfo_pattern = f'{number}{version_suffix}*.nfo' if version_suffix else f'{number}*.nfo'
            nfo_files = list(output_dir.glob(nfo_pattern))
            poster_file = output_dir / f'{number}{version_suffix}-poster.jpg' if version_suffix else output_dir / 'poster.jpg'
            if not poster_file.is_file():
                poster_file = output_dir / 'poster.jpg'
            thumb_file = output_dir / f'{number}{version_suffix}-thumb.jpg' if version_suffix else output_dir / 'thumb.jpg'
            if not thumb_file.is_file():
                thumb_file = output_dir / 'thumb.jpg'
            existing_images_valid = is_valid_image_file(poster_file) and (
                not thumb_file.is_file() or is_valid_image_file(thumb_file)
            )

            if nfo_files and existing_images_valid:
                print(f'[!]Found existing output directory: {output_dir}')
                print(f'[!]NFO file exists: {nfo_files[0].name}')
                print(f'[!]Poster file exists: {poster_file.name}')

                if conf.is_watermark():
                    if thumb_file.is_file():
                        add_mark(str(poster_file), str(thumb_file), cn_sub, leak, uncensored, hack, _4k, iso)
                        print('[+]Watermark added to existing poster and thumb')
                    else:
                        add_mark(str(poster_file), str(poster_file), cn_sub, leak, uncensored, hack, _4k, iso)
                        print('[+]Watermark added to existing poster')

                paste_file_to_folder(movie_path, str(output_dir), multi_part, number, part, version_suffix)
                move_subtitles(movie_path, str(output_dir), multi_part, number, part, version_suffix)

                print('[+]Skipped scraping, NFO and poster already exist in output directory')
                print("[*]======================================================")
                return
            break

    json_data = get_data_from_json(number, oCC, specified_source, specified_url)

    if not json_data:
        moveFailedFolder(movie_path)
        return

    if json_data["number"] != number:
        number = json_data["number"]
    imagecut = json_data.get('imagecut')
    tag = json_data.get('tag')

    if re.search(r'[-_]CD\d+', movie_filename, re.IGNORECASE):
        multi_part = True
        part = re.findall(r'[-_]CD\d+', movie_filename, re.IGNORECASE)[0].upper()

    unce = json_data.get('无码')
    uncensored = int(unce) if isinstance(unce, bool) else int(is_uncensored(number))

    if hack:
        uncensored = False

    if '4K' in tag:
        tag.remove('4K')

    if '无码破解' in tag:
        tag.remove('无码破解')

    matchObj = re.match(r'(^([A-Za-z]{2,5})([0-9]{3,4})$)', json_data['number'])
    if matchObj:
        json_data['number'] = f"{matchObj.group(2)}-{matchObj.group(3)}"

    number = json_data['number']
    if conf.debug():
        debug_print(json_data)

    cover = json_data.get('cover')
    ext = image_ext(cover)
    fanart_path = f"{number}{version_suffix}-fanart{ext}"
    poster_path = f"{number}{version_suffix}-poster{ext}"
    thumb_path = f"{number}{version_suffix}-thumb{ext}"

    # main_mode  1: 刮削模式  2: 整理模式  3: 不改变路径刮削
    if conf.main_mode() == 1:
        path = create_folder(json_data)
        if multi_part == 1:
            number += part

        if imagecut == 3:
            if 'headers' in json_data:
                small_cover_check(path, poster_path, json_data.get('cover_small'), movie_path, json_data)
            else:
                small_cover_check(path, poster_path, json_data.get('cover_small'), movie_path)

        if 'headers' in json_data:
            if not image_download(cover, fanart_path, thumb_path, path, movie_path, json_data):
                return
        else:
            if not image_download(cover, fanart_path, thumb_path, path, movie_path):
                return

        if not multi_part or part.lower() == '-cd1':
            try:
                if conf.is_trailer() and json_data.get('trailer'):
                    trailer_download(json_data.get('trailer'), version_suffix, number, path, movie_path)

                if conf.is_extrafanart() and json_data.get('extrafanart'):
                    if 'headers' in json_data:
                        extrafanart_download(json_data.get('extrafanart'), path, number, movie_path, json_data)
                    else:
                        extrafanart_download(json_data.get('extrafanart'), path, number, movie_path)

                if conf.download_actor_photo_for_kodi():
                    actor_photo_download(json_data.get('actor_photo'), path, number)
            except:
                pass

        cutImage(imagecut, path, thumb_path, poster_path, bool(conf.face_uncensored_only() and not uncensored))

        if multi_part and conf.jellyfin_multi_part_fanart():
            linkImage(path, number_th, part, version_suffix, ext)

        paste_file_to_folder(movie_path, path, multi_part, number, part, version_suffix)

        move_status = move_subtitles(movie_path, path, multi_part, number, part, version_suffix)
        if move_status:
            cn_sub = True
        if conf.is_watermark():
            add_mark(os.path.join(path, poster_path), os.path.join(path, thumb_path), cn_sub, leak, uncensored,
                     hack, _4k, iso)

        print_files(path, version_suffix, json_data.get('naming_rule'), part, cn_sub, json_data, movie_path, tag,
                    json_data.get('actor_list'), leak, uncensored, hack,
                    _4k, fanart_path, poster_path, thumb_path, iso)

    elif conf.main_mode() == 2:
        path = create_folder(json_data)
        paste_file_to_folder_mode2(movie_path, path, multi_part, number, part, version_suffix)
        move_subtitles(movie_path, path, multi_part, number, part, version_suffix)

    elif conf.main_mode() == 3:
        path = str(Path(movie_path).parent)
        if multi_part == 1:
            number += part

        if imagecut == 3:
            if 'headers' in json_data:
                small_cover_check(path, poster_path, json_data.get('cover_small'), movie_path, json_data)
            else:
                small_cover_check(path, poster_path, json_data.get('cover_small'), movie_path)

        if 'headers' in json_data:
            if not image_download(cover, fanart_path, thumb_path, path, movie_path, json_data):
                return
        else:
            if not image_download(cover, fanart_path, thumb_path, path, movie_path):
                return

        if not multi_part or part.lower() == '-cd1':
            try:
                if conf.is_trailer() and json_data.get('trailer'):
                    trailer_download(json_data.get('trailer'), version_suffix, number, path, movie_path)

                if conf.is_extrafanart() and json_data.get('extrafanart'):
                    if 'headers' in json_data:
                        extrafanart_download(json_data.get('extrafanart'), path, number, movie_path, json_data)
                    else:
                        extrafanart_download(json_data.get('extrafanart'), path, number, movie_path)

                if conf.download_actor_photo_for_kodi():
                    actor_photo_download(json_data.get('actor_photo'), path, number)
            except:
                pass

        cutImage(imagecut, path, fanart_path, poster_path, bool(conf.face_uncensored_only() and not uncensored))

        if conf.is_watermark():
            add_mark(os.path.join(path, poster_path), os.path.join(path, fanart_path), cn_sub, leak, uncensored, hack,
                     _4k, iso)

        if multi_part and conf.jellyfin_multi_part_fanart():
            linkImage(path, number_th, part, version_suffix, ext)

        print_files(path, version_suffix, json_data.get('naming_rule'), part, cn_sub, json_data, movie_path,
                    tag, json_data.get('actor_list'), leak, uncensored, hack, _4k, fanart_path,
                    poster_path, thumb_path, iso)
