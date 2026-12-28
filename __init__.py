"""
Copyright 2021 Sketchfab
Copyright 2025 Icosa Foundation

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

    https://www.apache.org/licenses/LICENSE-2.0

Unless required by applicable law or agreed to in writing, software
distributed under the License is distributed on an "AS IS" BASIS,
WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
See the License for the specific language governing permissions and
limitations under the License.

This file has been modified from its original version.
"""
from collections import OrderedDict
import functools
import glob
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import urllib
import urllib.parse
from uuid import UUID

import requests

import bpy
import bpy.utils.previews
from bpy.props import (StringProperty,
                       EnumProperty,
                       BoolProperty,
                       IntProperty,
                       PointerProperty)

bl_info = {
    'name': 'Icosa Gallery Addon',
    'description': 'Browse, download from and publish to the Icosa 3D models Gallery',
    'author': 'Icosa Foundation',
    'license': 'SPDX:GPL-3.0-or-later',
    'deps': '',
    'version': (0, 0, 1),
    "blender": (4, 2, 0),
    'location': 'View3D > Tools > Icosa Gallery',
    'warning': '',
    'wiki_url': 'https://github.com/icosa-foundation/icosa-blender-plugin/releases',
    'tracker_url': 'https://github.com/icosa-foundation/icosa-blender-plugin/issues',
    'link': 'https://github.com/icosa-foundation/icosa-blender-plugin',
    'support': 'COMMUNITY',
    'category': 'Import-Export'
}
bl_info['blender'] = getattr(bpy.app, "version")


PLUGIN_VERSION = str(bl_info['version']).strip('() ').replace(',', '.')
preview_collection = {}
thumbnailsProgress = set([])
ongoingSearches = set([])
is_plugin_enabled = False


# --- Helpers to resolve addon id under Blender Extensions ---
def _addon_key():
    # In extensions, __package__/__name__ can be like 'bl_ext.icosa_gallery_addon'
    # Preferences expect the plain addon id: 'icosa_gallery_addon'
    pkg = __package__ or __name__
    return pkg.split('.')[-1]


def _get_addon_preferences():
    try:
        addons = bpy.context.preferences.addons
    except Exception:
        return None
    key = _addon_key()
    pref_wrap = addons.get(key)
    if pref_wrap is not None:
        return pref_wrap.preferences
    # Fallback: search by suffix match (defensive)
    try:
        for k, v in addons.items():
            if str(k).endswith(key):
                return v.preferences
    except Exception:
        pass
    return None

class Config:

    ADDON_NAME = 'io_icosa_gallery'
    GITHUB_REPOSITORY_URL = 'https://github.com/icosa-foundation/blender-plugin'
    GITHUB_REPOSITORY_API_URL = 'https://api.github.com/repos/icosa-foundation/blender-plugin'
    # CLIENTID = ''
    ICOSA_URL = 'https://icosa.gallery'
    ICOSA_GET_DEVICE_CODE = f'{ICOSA_URL}/device'
    ICOSA_EMAIL_AUTH = f'{ICOSA_URL}/login'  # Not currently used
    ICOSA_SIGNUP = f'{ICOSA_URL}/register'
    ICOSA_REPORT_URL = f'{ICOSA_URL}/contact'

    ICOSA_API = 'https://api.icosa.gallery/v1'
    # API Documentation: https://api.icosa.gallery/v1/openapi.json

    ICOSA_MODEL = f'{ICOSA_API}/assets'
    ICOSA_UPLOAD = f'{ICOSA_API}/users/me/assets'
    ICOSA_DEVICE_AUTH = f'{ICOSA_API}/login/device_login'

    ICOSA_ME = f'{ICOSA_API}/users/me'

    # Always filter by remixable except for your own models
    BASE_SEARCH_OWN_MODELS = f'{ICOSA_ME}/assets?'
    BASE_SEARCH_LIKED_MODELS = f'{ICOSA_ME}/likedassets?license=REMIXABLE&'
    BASE_SEARCH = f'{ICOSA_API}/assets?license=REMIXABLE'

    # Collections endpoints
    BASE_COLLECTIONS = f'{ICOSA_API}/collections'
    BASE_COLLECTIONS_OWN = f'{ICOSA_ME}/collections'
    # TODO remove the need for default search
    # Instead construct it from the initial UI values
    DEFAULT_SEARCH = f'{BASE_SEARCH}&orderBy=BEST&format=-TILT'

    ICOSA_PLUGIN_VERSION = '{}/releases'.format(GITHUB_REPOSITORY_API_URL)

    # Those will be set during plugin initialization, or upon setting a new cache directory
    ICOSA_TEMP_DIR = ""
    ICOSA_THUMB_DIR = ""
    ICOSA_MODEL_DIR = ""

    ICOSA_CATEGORIES = (
        ('ALL', 'All categories', 'All categories'),
        ('ANIMALS', 'Animals & Pets', 'Animals & Pets'),
        ('ARCHITECTURE', 'Architecture', 'Architecture'),
        ('ART', 'Art', 'Art'),
        ('CULTURE', 'Culture & Humanity', 'Culture & Humanity'),
        ('EVENTS', 'Current Events', 'Current Events'),
        ('FOOD', 'Food & Drink', 'Food & Drink'),
        ('HISTORY', 'History', 'History'),
        ('HOME', 'Furniture & Home', 'Furniture & Home'),
        ('MISCELLANEOUS', 'Miscellaneous', 'Miscellaneous'),
        ('NATURE', 'Nature', 'Nature'),
        ('OBJECTS', 'Objects', 'Objects'),
        ('PEOPLE', 'People & Characters', 'People & Characters'),
        ('PLACES', 'Places & Scenes', 'Places & Scenes'),
        ('SCIENCE', 'Science', 'Science'),
        ('SPORTS', 'Sports & Fitness', 'Sports & Fitness'),
        ('TECH', 'Tools & Technology', 'Tools & Technology'),
        ('TRANSPORT', 'Transport', 'Transport'),
        ('TRAVEL', 'Travel & Leisure', 'Travel & Leisure')
    )

    ICOSA_FACECOUNT = (
        ('ANY', "All", ""),
        ('10K', "Up to 10k", ""),
        ('50K', "10k to 50k", ""),
        ('100K', "50k to 100k", ""),
        ('250K', "100k to 250k", ""),
        ('250KP', "250k +", "")
    )

    ICOSA_SORT_BY = (
        ('BEST', "Best", ""),
        ('NEWEST', "Newest", ""),
        ('OLDEST', "Oldest", ""),
        ('TRIANGLE_COUNT', "Triangle Count", ""),
        ('LIKED_TIME', "Recently Liked", ""),
        ('UPDATE_TIME', "Recently Updated", ""),
        ('LIKES', "Most Likes", ""),
        ('DOWNLOADS', "Most Downloads", ""),
        ('DISPLAY_NAME', "Title", ""),
        ('AUTHOR_NAME', "Author", "")
    )

    ICOSA_SEARCH_DOMAIN = (
        ('DEFAULT', "Whole site", "", 0),
        ('OWN', "Your Models", "", 1),
        ('LIKED', "Your Likes", "", 2),
        ('COLLECTIONS', "All Collections", "", 3),
        ('OWN_COLLECTIONS', "Your Collections", "", 4)
    )

    MAX_THUMBNAIL_HEIGHT = 256

    ICOSA_UPLOAD_LIMITS = {
        "basic": 100 * 1024 * 1024,
    }

class Utils:
    def humanify_size(size):
        suffix = 'B'
        readable = size

        # Megabyte
        if size > 1048576:
            suffix = 'MB'
            readable = size / 1048576.0
        # Kilobyte
        elif size > 1024:
            suffix = 'KB'
            readable = size / 1024.0

        readable = round(readable, 2)
        return '{}{}'.format(readable, suffix)

    def humanify_number(number):
        suffix = ''
        readable = number

        if number > 1000000:
            suffix = 'M'
            readable = number / 1000000.0

        elif number > 1000:
            suffix = 'K'
            readable = number / 1000.0

        readable = round(readable, 2)
        return '{}{}'.format(readable, suffix)

    def thumbnail_file_exists(asset_id):
        return os.path.exists(os.path.join(Config.ICOSA_THUMB_DIR, '{}.png'.format(asset_id)))

    @staticmethod
    def clean_thumbnail_directory():
        if not os.path.exists(Config.ICOSA_THUMB_DIR):
            return

        from os import listdir
        for file in listdir(Config.ICOSA_THUMB_DIR):
            os.remove(os.path.join(Config.ICOSA_THUMB_DIR, file))

    def clean_downloaded_model_dir(asset_id):
        shutil.rmtree(os.path.join(Config.ICOSA_MODEL_DIR, asset_id))

    def get_thumbnail_url(thumbnails_json):
        best_thumbnail = thumbnails_json['url']
        return best_thumbnail

    @staticmethod
    def setup_plugin():
        if not os.path.exists(Config.ICOSA_THUMB_DIR):
            os.makedirs(Config.ICOSA_THUMB_DIR)

    def get_asset_id_from_model_url(model_url):
        try:
            return model_url.split('/')[5]
        except:
            ShowMessage("ERROR", "Url parsing error", "Error getting assetId from url: {}".format(model_url))
            return None

    def clean_node_hierarchy(objects, root_name):
        """
        Removes the useless nodes in a hierarchy
        TODO: Keep the transform (might impact Yup/Zup)
        """
        # Find the parent object
        root = None
        for object in objects:
            if object.parent is None:
                root = object
        if root is None:
            return None

        # Go down its hierarchy until one child has multiple children, or a single mesh
        # Keep the name while deleting objects in the hierarchy
        diverges = False
        while diverges==False:
            children = root.children
            if children is not None:

                if len(children)>1:
                    diverges = True
                    root.name = root_name

                if len(children)==1:
                    if children[0].type != "EMPTY":
                        diverges = True
                        root.name = root_name
                        if children[0].type == "MESH": # should always be the case
                            matrixcopy = children[0].matrix_world.copy()
                            children[0].parent = None
                            children[0].matrix_world = matrixcopy
                            bpy.data.objects.remove(root)
                            children[0].name = root_name
                            root = children[0]

                    elif children[0].type == "EMPTY":
                        diverges = False
                        matrixcopy = children[0].matrix_world.copy()
                        children[0].parent = None
                        children[0].matrix_world = matrixcopy
                        bpy.data.objects.remove(root)
                        root = children[0]
            else:
                break

        # Select the root Empty node
        root.select_set(True)

    def is_valid_uid(uid_to_test, version=4):
        try:
            uid_obj = UUID(hex=uid_to_test, version=version)
            return True
        except ValueError:
            return False

class Cache:
    ICOSA_CACHE_FILE = os.path.join(
        bpy.utils.user_resource("SCRIPTS", path="icosa_cache", create=True),
        ".cache"
    )  # Use a user path to avoid permission-related errors

    @staticmethod
    def read():
        if not os.path.exists(Cache.ICOSA_CACHE_FILE):
            return {}

        with open(Cache.ICOSA_CACHE_FILE, 'rb') as f:
            data = f.read().decode('utf-8')
            return json.loads(data)

    def get_key(key):
        cache_data = Cache.read()
        if key in cache_data:
            return cache_data[key]

    def save_key(key, value):
        cache_data = Cache.read()
        cache_data[key] = value
        with open(Cache.ICOSA_CACHE_FILE, 'wb+') as f:
            f.write(json.dumps(cache_data).encode('utf-8'))

    def delete_key(key):
        cache_data = Cache.read()
        if key in cache_data:
            del cache_data[key]

        with open(Cache.ICOSA_CACHE_FILE, 'wb+') as f:
            f.write(json.dumps(cache_data).encode('utf-8'))


# helpers
def get_icosa_login_props():
    return bpy.context.window_manager.icosa_api


def get_icosa_props():
    return bpy.context.window_manager.icosa_browser


def get_icosa_props_proxy():
    return bpy.context.window_manager.icosa_browser_proxy


def get_icosa_model(asset_id):
    icosa_props = get_icosa_props()
    if "current" in icosa_props.search_results and asset_id in icosa_props.search_results["current"]:
        return icosa_props.search_results['current'][asset_id]
    else:
        return None


def run_default_search():
    searchthr = GetRequestThread(Config.DEFAULT_SEARCH, parse_results)
    searchthr.start()


def get_plugin_enabled():
    global is_plugin_enabled
    return is_plugin_enabled


def refresh_search(self, context):
    pprops = get_icosa_props_proxy()
    if pprops.is_refreshing:
        return

    props = get_icosa_props()

    if pprops.search_domain != props.search_domain:
        props.search_domain = pprops.search_domain
        # get_sorting_options(context)
    if pprops.sort_by != props.sort_by:
        props.sort_by = pprops.sort_by

    if 'current' in props.search_results:
        del props.search_results['current']

    props.query = pprops.query
    props.curated = pprops.curated
    props.include_tiltbrush = pprops.include_tiltbrush
    props.categories = pprops.categories
    props.face_count = pprops.face_count
    bpy.ops.wm.icosa_search('EXEC_DEFAULT')


def set_login_status(status_type, status):
    login_props = get_icosa_login_props()
    login_props.status = f"{status}"
    login_props.status_type = status_type


def set_import_status(status):
    props = get_icosa_props()
    props.import_status = status


# Simple wrapper around requests.get for debugging purposes
def requests_get(*args, **kwargs):
    return requests.get(*args, **kwargs)


class IcosaApi:

    def __init__(self):
        self.access_token = ''
        self.api_token = ''
        self.headers = {}
        self.username = ''
        self.display_name = ''
        self.next_results_url = None
        self.prev_results_url = None

    def build_headers(self):
        if self.access_token:
            self.headers = {'Authorization': 'Bearer ' + self.access_token}
        elif self.api_token:
            self.headers = {'Authorization': 'Token ' + self.api_token}
        else:
            print("Empty authorization header")
            self.headers = {}

    def login(self, email, password, api_token):
        bpy.ops.wm.login_modal('INVOKE_DEFAULT')

    def is_user_logged(self):
        if (self.access_token or self.api_token) and self.headers:
            return True

        return False

    def logout(self):
        self.access_token = ''
        self.api_token = ''
        self.headers = {}
        Cache.delete_key('username')
        Cache.delete_key('access_token')
        Cache.delete_key('api_token')
        Cache.delete_key('key')

        props = get_icosa_props()
        #props.search_domain = "DEFAULT"
        if 'current' in props.search_results:
            del props.search_results['current']
        pprops = get_icosa_props_proxy()
        #pprops.search_domain = "DEFAULT"

        bpy.ops.wm.icosa_search('EXEC_DEFAULT')

    def request_user_info(self):
        requests_get(Config.ICOSA_ME, headers=self.headers, hooks={'response': self.parse_user_info})

    def get_user_info(self):
        if self.display_name:
            return '{}'.format(self.display_name)
        else:
            return ('', '')

    def parse_user_info(self, r, *args, **kargs):
        if r.status_code == 200:
            user_data = r.json()
            self.username = user_data['email']
            self.display_name = user_data['displayName']
        else:
            set_login_status('ERROR', 'Not logged in')
            ShowMessage("ERROR", "Failed to authenticate", f"{r.status_code} - {r.text}")
            self.access_token = ''
            self.api_token = ''
            self.headers = {}

    def request_thumbnail(self, thumbnails_json, asset_id):
        # Avoid requesting twice the same data
        if asset_id not in thumbnailsProgress:
            thumbnailsProgress.add(asset_id)
            url = Utils.get_thumbnail_url(thumbnails_json)
            thread = ThumbnailCollector(url, asset_id)
            thread.start()

    def request_model_info(self, asset_id, callback=None):
        if callback is None:
            callback = self.handle_model_info
        callback = functools.partial(callback, asset_id)
        url = f"{Config.ICOSA_MODEL}/{asset_id}"
        model_infothr = GetRequestThread(url, callback, self.headers)
        model_infothr.start()

    def handle_model_info(self, r, asset_id, *args, **kwargs):
        icosa_props = get_icosa_props()

        # Dirty fix to avoid processing obsolete result data
        if 'current' not in icosa_props.search_results or asset_id is None or asset_id not in icosa_props.search_results['current']:
            return

        model = icosa_props.search_results['current'][asset_id]
        json_data = r.json()
        model.license = json_data.get('license', {})
        icosa_props.search_results['current'][asset_id] = model

    def search(self, query, search_cb):
        icosa_props = get_icosa_props()

        if icosa_props.search_domain == "OWN":
            url = Config.BASE_SEARCH_OWN_MODELS
        elif icosa_props.search_domain == "LIKED":
            url = Config.BASE_SEARCH_LIKED_MODELS
        elif icosa_props.search_domain == "COLLECTIONS":
            url = Config.BASE_COLLECTIONS + '?'
        elif icosa_props.search_domain == "OWN_COLLECTIONS":
            url = Config.BASE_COLLECTIONS_OWN + '?'
        else:
            url = Config.BASE_SEARCH

        search_query = '{}{}'.format(url, query)
        if search_query not in ongoingSearches:
            ongoingSearches.add(search_query)
            searchthr = GetRequestThread(search_query, search_cb, self.headers)
            searchthr.start()

    def search_cursor(self, url, search_cb):
        requests_get(url, headers=self.headers, hooks={'response': search_cb})

    def browse_collection(self, collection_id, search_cb):
        """Browse assets within a specific collection"""
        icosa_props = get_icosa_props()

        # Determine which collection endpoint to use based on current search domain
        if icosa_props.search_domain == "OWN_COLLECTIONS":
            url = f"{Config.BASE_COLLECTIONS_OWN}/{collection_id}"
        else:
            url = f"{Config.BASE_COLLECTIONS}/{collection_id}"

        if url not in ongoingSearches:
            ongoingSearches.add(url)
            searchthr = GetRequestThread(url, search_cb, self.headers)
            searchthr.start()

    def create_collection(self, name, description, visibility, callback):
        """Create a new collection"""
        url = Config.BASE_COLLECTIONS_OWN
        data = {
            'name': name,
            'description': description,
            'visibility': visibility
        }
        headers = self.headers.copy()
        headers['Content-Type'] = 'application/json'
        thread = PostRequestThread(url, data, callback, headers)
        thread.start()

    def add_asset_to_collection(self, collection_id, asset_id, callback):
        """Add an asset to a collection using PATCH"""
        url = f"{Config.BASE_COLLECTIONS_OWN}/{collection_id}"

        # PATCH with asset_url array (just asset IDs, not full URLs)
        data = {
            'asset_url': [asset_id]
        }

        headers = self.headers.copy()
        headers['Content-Type'] = 'application/json'
        thread = PatchRequestThread(url, data, callback, headers)
        thread.start()

    def fetch_user_collections(self, callback):
        """Fetch user's collections for dropdown"""
        url = Config.BASE_COLLECTIONS_OWN
        thread = GetRequestThread(url, callback, self.headers)
        thread.start()

    def write_model_info(self, title, author, author_url, _license, asset_id):
        try:
            downloadHistory = getattr(_get_addon_preferences(), 'downloadHistory', "")
            if downloadHistory != "":
                downloadHistory = os.path.abspath(downloadHistory)
                createFile = False
                if not os.path.exists(downloadHistory):
                    createFile = True
                with open(downloadHistory, 'a+') as f:
                    if createFile:
                        f.write("Model name, Author name, Author url, License, Model link,\n")
                    f.write("{}, {}, https://icosa.gallery/{}, {}, https://icosa.gallery/view/{},\n".format(
                        title.replace(",", " "),
                        author.replace(",", " "),
                        author_url.replace(",", " "),
                        _license.replace(",", " "),
                        asset_id
                    ))
        except:
            print("Error encountered while saving data to history file")

    def parse_model_info_request(self, r, *args, **kargs):
        try:
            if r.status_code == 200:
                result = r.json()
                _title = result['displayName']
                _author = result['authorName']
                _username = result['authorId']
                _license = result["license"]
                _asset_id = result['assetId']
                self.write_model_info(_title, _author, _username, _license, _asset_id)
            else:
                print("Error encountered while getting model info ({})\n{}\n{}".format(r.status_code, r.url, str(r.json())))
        except:
            print("Error encountered while parsing model info request: {}".format(r.url))

    def download_model(self, asset_id):
        icosa_model = get_icosa_model(asset_id)
        if icosa_model is not None:  # The model comes from the search results
            if icosa_model.zip_archive_url:  # TODO handle expiration: and (time.time() - icosa_model.time_url_requested < icosa_model.url_expires):
                self.get_download(icosa_model.zip_archive_url, [], asset_id, icosa_model.title)
            elif icosa_model.download_url:
                self.get_download(icosa_model.download_url, icosa_model.resource_urls, asset_id, icosa_model.title)
        else:  # Model comes from a direct link
            icosa_props = get_icosa_props()
            # TODO

    def get_download(self, main_url, additional_urls, asset_id, title):

        main_filename = urllib.parse.urlparse(main_url).path.split('/')[-1]
        # If the main url is a zip file, we never need to download additional files
        if main_filename.endswith('.zip'):
            additional_urls = []

        if main_url is None:
            print('Url is None')
            return

        temp_dir = os.path.join(Config.ICOSA_MODEL_DIR, asset_id)
        if not os.path.exists(temp_dir):
            os.makedirs(temp_dir)

        all_urls = [main_url] + additional_urls

        main_resource_path = None

        for url in all_urls:
            resource_filename = urllib.parse.urlparse(url).path.split('/')[-1]

            resource_path = os.path.join(temp_dir, resource_filename)
            if not main_resource_path:
                main_resource_path = resource_path

            if not os.path.exists(resource_path):  # Not downloaded yet

                # wm = bpy.context.window_manager
                # wm.progress_begin(0, 100)
                # set_log("Downloading model..")

                with open(resource_path, "wb") as f:
                    req = requests_get(url, stream=True)
                    f.write(req.content)

                # TODO: Handle progress
                #     total_length = req.headers.get('content-length')
                #     if total_length is None:  # no content length header
                #         f.write(req.content)
                #     else:
                #         dl = 0
                #         total_length = int(total_length)
                #         for data in req.iter_content(chunk_size=4096):
                #             dl += len(data)
                #             f.write(data)
                #             done = int(100 * dl / total_length)
                #             wm.progress_update(done)
                #             set_log("Downloading model..{}%".format(done))
                # wm.progress_end()
            else:
                print('Model already downloaded')

        model_path = None
        if main_filename.endswith('.zip'):
            extract_path = unzip_archive(resource_path)
            # Get the first gltf file in the extracted directory
            # TODO Handle scenario where there are zero or multiple gltf files
            gltf_files = glob.glob(os.path.join(extract_path, '*.gltf'))
            obj_files = glob.glob(os.path.join(extract_path, '*.obj'))
            if gltf_files:
                model_path = gltf_files[0]
            elif obj_files:
                model_path = obj_files[0]
        else:
            model_path = main_resource_path

        if model_path:
            try:
                import_model(model_path, asset_id, title)
            except Exception as e:
                import traceback
                print(traceback.format_exc())
        else:
            ShowMessage("ERROR", "Download error", "Failed to download model (url might be invalid)")
            model = get_icosa_model(asset_id)
            set_import_status("Import model ({})".format(model.download_size if model.download_size else 'fetching data'))
        return


class IcosaLoginProps(bpy.types.PropertyGroup):
    def update_tr(self, context):
        self.status = ''
        if self.email != self.last_username or self.password != self.last_password:
            self.last_username = self.email
            self.last_password = self.password
            if not self.password:
                set_login_status('ERROR', 'Password is empty')
            bpy.ops.wm.icosa_login('EXEC_DEFAULT')


    email: StringProperty(
        name="email",
        description="User email",
        default=""
    )

    api_token: StringProperty(
        name="API Token",
        description="User API Token",
        default=""
    )

    device_code: StringProperty(
        name="Device Code",
        description="User Device Code",
        default=""
    )

    use_mail: BoolProperty(
            name="Use mail / password",
            description="Use mail/password login or API Token",
            default=False,
    )

    use_device_code: BoolProperty(
            name="Use device code",
            description="Use device code login or API Token",
            default=True,
    )

    password: StringProperty(
        name="password",
        description="User password",
        subtype='PASSWORD',
        default="",
        update=update_tr
    )

    access_token: StringProperty(
            name="access_token",
            description="oauth access token",
            subtype='PASSWORD',
            default=""
            )

    status: StringProperty(name='', default='')
    status_type: EnumProperty(
            name="Login status type",
            items=(
                ('ERROR', "Error", ""),
                ('INFO', "Information", ""),
                ('FILE_REFRESH', "Progress", "")
            ),
            description="Determines which icon to use",
            default='FILE_REFRESH'
            )

    last_username: StringProperty(default="default")
    last_password: StringProperty(default="default")

    icosa_api = IcosaApi()

def get_available_search_domains(self, context):
    search_domains = [domain for domain in Config.ICOSA_SEARCH_DOMAIN]
    return tuple(search_domains)

def get_sorting_options(self, context):
    props = get_icosa_props()
    sort_options = Config.ICOSA_SORT_BY
    if props.search_domain != "LIKED":
        sort_options = [option for option in sort_options if option[0] != 'LIKED_TIME']
    return sort_options

class IcosaBrowserPropsProxy(bpy.types.PropertyGroup):
    # Search
    query: StringProperty(
        name="",
        update=refresh_search,
        description="Query to search",
        default="",
        options={'SKIP_SAVE'}
    )

    categories: EnumProperty(
        name="Categories",
        items=Config.ICOSA_CATEGORIES,
        description="Show only models of category",
        default='ALL',
        update=refresh_search
    )
    face_count: EnumProperty(
        name="Face Count",
        items=Config.ICOSA_FACECOUNT,
        description="Determines which meshes are exported",
        default='ANY',
        update=refresh_search
    )

    sort_by: EnumProperty(
        name="Sort by",
        items=get_sorting_options,
        description="Sort ",
        update=refresh_search,
    )

    curated: BoolProperty(
        name="Curated",
        description="Show only curated models",
        default=True,
        update=refresh_search
    )

    include_tiltbrush: BoolProperty(
        name="Open Brush Sketches",
        description="Include sketches from Open Brush (or Tilt Brush)",
        default=False,
        update=refresh_search
    )

    search_domain: EnumProperty(
        name="",
        items=get_available_search_domains,
        description="Search domain ",
        update=refresh_search
    )

    is_refreshing: BoolProperty(
        name="Refresh",
        description="Refresh",
        default=False,
    )
    expanded_filters: bpy.props.BoolProperty(default=False)

class IcosaBrowserProps(bpy.types.PropertyGroup):
    # Search
    query: StringProperty(
        name="Search",
        description="Query to search",
        default=""
    )

    categories: EnumProperty(
        name="Categories",
        items=Config.ICOSA_CATEGORIES,
        description="Show only models of category",
        default='ALL',
    )

    face_count: EnumProperty(
        name="Face Count",
        items=Config.ICOSA_FACECOUNT,
        description="Determines which meshes are exported",
        default='ANY',
    )

    sort_by: EnumProperty(
        name="Sort by",
        items=get_sorting_options,
        description="Sort ",
    )

    curated: BoolProperty(
        name="Curated",
        description="Show only curated models",
        default=True,
    )

    include_tiltbrush: BoolProperty(
        name="Open Brush Sketches",
        description="Include sketches from Open Brush (or Tilt Brush)",
        default=False,
    )

    search_domain: EnumProperty(
        name="Search domain",
        items=get_available_search_domains,
        description="Search domain ",
    )

    status: StringProperty(name='status', default='idle')

    use_preview: BoolProperty(
        name="Use Preview",
        description="Show results using preview widget instead of regular buttons with thumbnails as icons",
        default=True
        )

    search_results = {}
    current_key: StringProperty(name='current', default='current')
    has_searched_next: BoolProperty(name='next', default=False)
    has_searched_prev: BoolProperty(name='prev', default=False)

    icosa_api = IcosaLoginProps.icosa_api
    custom_icons = bpy.utils.previews.new()
    has_loaded_thumbnails: BoolProperty(default=False)

    is_latest_version: IntProperty(default=-1)

    import_status: StringProperty(name='import', default='')

    manualImportBoolean: BoolProperty(
            name="Import from url",
            description="Import a downloadable model from a url",
            default=False,
            )
    manualImportPath: StringProperty(
            name="Url",
            description="Paste full model url:\n* https://icosa.gallery/view/5rf3YuZfJAW",
            default="",
            maxlen=1024,
            options={'TEXTEDIT_UPDATE'})

    # Collection browsing state
    browsing_collection: BoolProperty(
        name="Browsing Collection",
        description="Whether currently viewing assets within a collection",
        default=False
    )
    current_collection_id: StringProperty(
        name="Current Collection",
        description="ID of the collection currently being viewed",
        default=""
    )
    current_collection_name: StringProperty(
        name="Collection Name",
        description="Name of the collection currently being viewed",
        default=""
    )

    # Collection creation properties
    new_collection_name: StringProperty(
        name="Name",
        description="Name of the new collection",
        default="",
        maxlen=100
    )
    new_collection_description: StringProperty(
        name="Description",
        description="Description of the new collection",
        default="",
        maxlen=500
    )
    new_collection_visibility: EnumProperty(
        name="Visibility",
        items=[
            ('PUBLIC', 'Public', 'Collection is visible to everyone'),
            ('UNLISTED', 'Unlisted', 'Collection is accessible via link only'),
            ('PRIVATE', 'Private', 'Collection is only visible to you')
        ],
        description="Who can view this collection",
        default='PUBLIC'
    )

    # Collection management
    user_collections = {}  # Dictionary to store user's collections for dropdown
    selected_collection_for_asset: StringProperty(
        name="Collection",
        description="Collection to add the asset to",
        default=""
    )


def list_current_results(self, context):
    icosa_props = get_icosa_props()

    # No results:
    if 'current' not in icosa_props.search_results:
        return preview_collection['default']

    if icosa_props.has_loaded_thumbnails and 'thumbnails' in preview_collection:
        return preview_collection['thumbnails']

    res = []
    missing_thumbnail = False
    if 'current' in icosa_props.search_results and len(icosa_props.search_results['current']):
        icosa_results = icosa_props.search_results['current']
        for i, result in enumerate(icosa_results):
            if result in icosa_results:
                item = icosa_results[result]
                # Handle both IcosaModel and IcosaCollection
                if isinstance(item, IcosaCollection):
                    # It's a collection
                    icon_key = f"collection_{item.collection_id}"
                    if icon_key in icosa_props.custom_icons:
                        res.append((item.collection_id, item.name, "", icosa_props.custom_icons[icon_key].icon_id, i))
                    else:
                        res.append((item.collection_id, item.name, "", preview_collection['icosa_icon']['0'].icon_id, i))
                        missing_thumbnail = True
                else:
                    # It's a model
                    if item.asset_id in icosa_props.custom_icons:
                        res.append((item.asset_id, item.title, "", icosa_props.custom_icons[item.asset_id].icon_id, i))
                    else:
                        res.append((item.asset_id, item.title, "", preview_collection['icosa_icon']['0'].icon_id, i))
                        missing_thumbnail = True
            else:
                print('Result issue')

    # Default element to avoid having an empty preview collection
    if not res:
        res.append(('NORESULTS', 'empty', "", preview_collection['icosa_icon']['0'].icon_id, 0))

    preview_collection['thumbnails'] = tuple(res)
    icosa_props.has_loaded_thumbnails = not missing_thumbnail
    return preview_collection['thumbnails']


def draw_create_collection_form(layout, context):
    """Draw UI for creating a new collection"""
    icosa_props = get_icosa_props()

    # Only show if user is logged in and viewing own collections
    if not icosa_props.icosa_api.is_user_logged():
        return

    if icosa_props.search_domain != "OWN_COLLECTIONS":
        return

    create_box = layout.box().column(align=True)
    create_box.label(text="Create New Collection", icon='ADD')

    create_box.prop(icosa_props, "new_collection_name")
    create_box.prop(icosa_props, "new_collection_description")
    create_box.prop(icosa_props, "new_collection_visibility")

    create_button = create_box.row()
    create_button.scale_y = 1.5
    create_button.operator("wm.icosa_create_collection", text="Create Collection", icon='OUTLINER_COLLECTION')

    layout.separator()


def draw_collection_info(layout, collection, context):
    ui_collection_props = layout.box().column(align=True)

    row = ui_collection_props.row()
    row.label(text="{}".format(collection.name), icon='OUTLINER_COLLECTION')

    if collection.description:
        ui_collection_props.label(text='{}'.format(collection.description), icon='TEXT')

    # Browse button
    browse_button = ui_collection_props.row()
    browse_button.operator("wm.icosa_browse_collection", text="Browse Collection", icon='RIGHTARROW').collection_id = collection.collection_id

    layout.separator()


def draw_model_info(layout, model, context):
    ui_model_props = layout.box().column(align=True)

    row = ui_model_props.row()
    row.label(text="{}".format(model.title), icon='OBJECT_DATA')
    row.operator("wm.icosa_view", text="", icon='LINKED').asset_id = model.asset_id

    ui_model_props.label(text='{}'.format(model.author), icon='ARMATURE_DATA')

    if model.license:
        ui_model_props.label(text='{}'.format(model.license), icon='TEXT')
    else:
        ui_model_props.label(text='Fetching license..')

    if model.face_count:
        ui_model_stats = ui_model_props.row()
        ui_model_stats.label(text='Faces: {}'.format(Utils.humanify_number(model.face_count)), icon='MESH_DATA')
    else:
        ui_model_props.label(text='Unknown face count..')

    layout.separator()


def draw_import_button(layout, model, context):

    import_ops = layout.row()
    icosa_props = get_icosa_props()
    tilt_urls = getattr(model, "tilt_urls", [])

    # Only require login for user-specific assets (OWN or LIKED domains)
    requires_login = icosa_props.search_domain in ("OWN", "LIKED")
    import_ops.enabled = (not requires_login or icosa_props.icosa_api.is_user_logged()) and bpy.context.mode == 'OBJECT'

    if requires_login and not icosa_props.icosa_api.is_user_logged():
        downloadlabel = 'Log in to download your models'
    elif bpy.context.mode != 'OBJECT':
        downloadlabel = "Import is available only in object mode"
    else:
        downloadlabel = "Import model"
        if model.download_size:
            downloadlabel += " ({})".format(model.download_size)
    if icosa_props.import_status:
        downloadlabel = icosa_props.import_status

    download_icon = 'IMPORT' if import_ops.enabled else 'INFO'
    import_ops.scale_y = 2.0
    # Some sketches only have a .tilt file
    if getattr(model, "has_model_format", True):
        import_ops.operator("wm.icosa_download", icon=download_icon, text=downloadlabel, translate=False, emboss=True).asset_id = model.asset_id
    elif not tilt_urls:
        import_ops.label(text="This add-on can't import this asset", icon='INFO')

    if tilt_urls:
        draw_tilt_import(layout, model, context, import_ops.enabled)


def draw_tilt_import(layout, model, context, enabled):
    if tilt_import_progress is not None:
        text, factor = tilt_import_progress
        layout.progress(factor=factor, text=text)
        layout.label(text="Press Esc to cancel")
        return
    row = layout.row()
    row.scale_y = 2.0
    row.enabled = enabled and has_tilt_importer()
    row.operator("wm.icosa_import_tilt", icon='GREASEPENCIL').asset_id = model.asset_id
    if has_tilt_importer():
        box = layout.box().column()
        box.label(text="Sketch import options")
        context.window_manager.open_brush_tilt.draw_options(box, context)
    else:
        layout.label(text="Needs the latest Open Brush Importer add-on", icon='INFO')


def draw_add_to_collection_button(layout, model, context):
    """Draw UI for adding asset to collection"""
    icosa_props = get_icosa_props()

    # Only show if user is logged in
    if not icosa_props.icosa_api.is_user_logged():
        return

    # Fetch user collections if not already loaded
    if not icosa_props.user_collections:
        icosa_props.icosa_api.fetch_user_collections(parse_user_collections_for_dropdown)

    # Show add to collection UI
    collection_box = layout.box().column(align=True)
    collection_box.label(text="Add to Collection", icon='OUTLINER_COLLECTION')

    # Add "Create New Collection" button at the top
    create_row = collection_box.row()
    create_row.operator("wm.icosa_create_collection_with_asset", text="[New Collection]", icon='ADD').asset_id = model.asset_id

    # Show existing collections
    if icosa_props.user_collections:
        for collection_id, collection in icosa_props.user_collections.items():
            row = collection_box.row()
            op = row.operator("wm.icosa_add_asset_to_collection", text=collection.name, icon='COLLECTION_COLOR_01')
            op.collection_id = collection_id
            op.asset_id = model.asset_id

    layout.separator()


def set_log(log):
    get_icosa_props().status = f"log: {log}"


def unzip_archive(archive_path):
    if os.path.exists(archive_path):
        set_import_status('Unzipping model')
        import zipfile
        try:
            zip_ref = zipfile.ZipFile(archive_path, 'r')
            extract_dir = os.path.dirname(archive_path)
            zip_ref.extractall(extract_dir)
            zip_ref.close()
        except zipfile.BadZipFile:
            print('Error when dezipping file')
            os.remove(archive_path)
            print('Invaild zip. Try again')
            set_import_status('')
            return None, None
        return extract_dir

    else:
        print('ERROR: archive doesn\'t exist')


def run_async(func):
    from threading import Thread
    from functools import wraps

    @wraps(func)
    def async_func(*args, **kwargs):
        func_hl = Thread(target=func, args=args, kwargs=kwargs)
        func_hl.start()
        return func_hl

    return async_func


def convert_material_name(material_name, suffix_pattern):
    """
    Convert material name using the following algorithm:
    1. Strip common prefixes off incoming material names
    2. Look up in GUID mapping dictionary
    3. If no match, add "ob-" prefix to incoming material
    4. All matching is case-insensitive

    Args:
        material_name: Original material name from GLTF
        suffix_pattern: Pattern to remove (e.g., '.001') - deprecated but kept for compatibility

    Returns:
        Converted material name for matching with library
    """
    import re
    from . import name_mapping

    # Step 1: Strip common prefixes
    cleaned_name = material_name
    common_prefixes = ['material_', 'mat_', 'brush_', 'tilt_']
    for prefix in common_prefixes:
        if cleaned_name.lower().startswith(prefix):
            cleaned_name = cleaned_name[len(prefix):]
            break

    # Step 2: Check if this is a GUID and look it up in name_mapping
    # GUIDs are in format: xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx
    if re.match(r'^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$', cleaned_name):
        mapped_name = name_mapping.name_mapping.get(cleaned_name.lower())
        if mapped_name:
            return mapped_name

    # Step 3: Return cleaned name as-is (caller will try with "ob-" prefix if needed)
    return cleaned_name


def get_material_library_path():
    """
    Get the material library path, checking for default bundled file first

    Returns:
        Path to material library .blend file, or None if not found
    """
    # Get preferences
    preferences = _get_addon_preferences()

    # Check if user has specified a custom library path
    _mlp = getattr(preferences, 'materialLibraryPath', None)
    if _mlp and os.path.exists(_mlp):
        return _mlp

    # Check for default bundled library file
    addon_dir = os.path.dirname(os.path.realpath(__file__))
    default_library = os.path.join(addon_dir, "openbrush-materials.blend")

    if os.path.exists(default_library):
        return default_library

    return None


def swap_materials_from_library(imported_objects, asset_id):
    """
    Swap materials from imported GLTF with materials from library .blend file

    Args:
        imported_objects: List of newly imported objects
        asset_id: Asset ID of the imported model
    """
    try:
        # Get material library path (checks for default bundled file)
        library_path = get_material_library_path()

        if not library_path:
            print("Material library not configured or not found")
            return

        # Get suffix pattern from preferences
        preferences = _get_addon_preferences()
        suffix_pattern = getattr(preferences, 'materialSuffixPattern', "")

        print(f"Using material library: {library_path}")

        # Collect all materials used by imported objects
        imported_materials = set()
        material_to_objects = {}  # Track which objects use which materials

        for obj in imported_objects:
            if obj.type == 'MESH':
                for mat_slot in obj.material_slots:
                    if mat_slot.material:
                        mat_name = mat_slot.material.name
                        imported_materials.add(mat_name)
                        if mat_name not in material_to_objects:
                            material_to_objects[mat_name] = []
                        material_to_objects[mat_name].append((obj, mat_slot))

        if not imported_materials:
            print("No materials found on imported objects")
            return

        # Get list of existing materials before append (to track what gets added)
        existing_materials = set(bpy.data.materials[:])

        # Load materials from library blend file
        materials_to_append = {}  # Maps: imported_mat_name -> library_mat_name_to_append
        with bpy.data.libraries.load(library_path, link=False) as (data_from, data_to):
            # Get all available material names
            available_materials = data_from.materials

            # Check for duplicate base names in library
            base_names = {}
            for mat_name in available_materials:
                # Strip numeric suffixes to find base name
                import re
                base = re.sub(r'\.\d{3}$', '', mat_name)
                if base not in base_names:
                    base_names[base] = []
                base_names[base].append(mat_name)

            # Warn about duplicates
            for base, variants in base_names.items():
                if len(variants) > 1:
                    print(f"Warning: Library contains multiple variants of '{base}': {variants}")

            # Create case-insensitive lookup for available materials
            available_materials_lower = {mat.lower(): mat for mat in available_materials}

            # Match imported materials with library materials
            for imported_mat_name in imported_materials:
                converted_name = convert_material_name(imported_mat_name, suffix_pattern)
                matched_material = None

                # Try case-insensitive match with converted name
                if converted_name.lower() in available_materials_lower:
                    matched_material = available_materials_lower[converted_name.lower()]
                # Try with "ob-" prefix added (case-insensitive)
                elif ("ob-" + converted_name).lower() in available_materials_lower:
                    matched_material = available_materials_lower[("ob-" + converted_name).lower()]
                # Try original name as fallback (case-insensitive)
                elif imported_mat_name.lower() in available_materials_lower:
                    matched_material = available_materials_lower[imported_mat_name.lower()]

                if matched_material:
                    materials_to_append[imported_mat_name] = matched_material
                else:
                    print(f"No match found in library for material: {imported_mat_name}")

            # Append only the materials we need (don't rely on names after this)
            data_to.materials = [materials_to_append[name] for name in materials_to_append]

        # Identify the newly appended materials by comparing before/after
        newly_appended = [mat for mat in bpy.data.materials if mat not in existing_materials]

        # Create mapping: library_name_we_requested -> actual_material_object_we_got
        library_name_to_material = {}
        for mat in newly_appended:
            # Try to match back to what we requested
            # The appended material's name might have .001 etc added by Blender
            mat_base = mat.name
            # Strip any numeric suffix that Blender might have added
            import re
            mat_base_stripped = re.sub(r'\.\d{3}$', '', mat_base)

            # Match back to our requested library names
            for imported_name, library_name in materials_to_append.items():
                library_base = re.sub(r'\.\d{3}$', '', library_name)
                if mat_base == library_name or mat_base_stripped == library_base:
                    library_name_to_material[imported_name] = mat
                    break

        # Now swap the materials using the actual material objects
        swapped_count = 0
        for imported_mat_name in materials_to_append.keys():
            # Get the actual library material object
            library_mat = library_name_to_material.get(imported_mat_name)
            if not library_mat:
                print(f"Warning: Could not find appended material for: {imported_mat_name}")
                continue

            # Get the imported material we're replacing
            imported_mat = bpy.data.materials.get(imported_mat_name)

            # Replace material on all objects that use it
            if imported_mat_name in material_to_objects:
                for obj, mat_slot in material_to_objects[imported_mat_name]:
                    mat_slot.material = library_mat
                    swapped_count += 1

                # Remove the old imported material if it's no longer in use
                if imported_mat and imported_mat.users == 0:
                    bpy.data.materials.remove(imported_mat)

                print(f"Swapped material: {imported_mat_name} -> {library_mat.name}")

        if swapped_count > 0:
            set_import_status(f'Swapped {swapped_count} materials from library')
            print(f"Material swap complete: {swapped_count} material slots updated")
        else:
            print("No materials were swapped (no matches found in library)")

    except Exception as e:
        print(f"Error swapping materials: {e}")
        import traceback
        traceback.print_exc()


def import_model(model_path, asset_id, title):
    bpy.ops.wm.import_modal('INVOKE_DEFAULT', model_path=model_path, asset_id=asset_id, title=title)


# (text, fraction done) while a sketch is being imported
tilt_import_progress = None


def has_tilt_importer():
    return hasattr(bpy.types.WindowManager, "open_brush_tilt")


class DownloadCancelled(Exception):
    pass


def download_tilt(urls, path, on_progress=lambda done, total: None):
    """Download a sketch from the first working url. on_progress can raise DownloadCancelled"""
    error = None
    for url in urls:
        try:
            with requests_get(url, stream=True, timeout=30) as r:
                r.raise_for_status()
                total = int(r.headers.get("Content-Length") or 0)
                done = 0
                with open(path, "wb") as f:
                    for chunk in r.iter_content(64 * 1024):
                        # Archived links can return a web page instead of the file
                        if not done and not chunk.startswith((b"tilT", b"PK")):
                            raise ValueError(f"{url} is not a sketch")
                        f.write(chunk)
                        done += len(chunk)
                        on_progress(done, total)
            if done:
                return
            error = f"{url} is empty"
        except (requests.RequestException, ValueError) as e:
            error = e
    raise OSError(f"Couldn't download the sketch: {error}")


def build_search_request(query, curated, include_tiltbrush, face_count, category, sort_by):

    final_query = '&name={}'.format(query) if query else ''

    if curated:
        final_query = final_query + '&curated=true'

    if not include_tiltbrush:
        final_query = final_query + '&format=-TILT'

    if sort_by == 'NEWEST':
        final_query = final_query + '&orderBy=NEWEST'
    elif sort_by == 'OLDEST':
        final_query = final_query + '&orderBy=OLDEST'
    elif sort_by == 'BEST':
        final_query = final_query + '&orderBy=BEST'
    elif sort_by == 'TRIANGLE_COUNT':
        final_query = final_query + '&orderBy=TRIANGLE_COUNT'
    elif sort_by == 'LIKED_TIME':
        final_query = final_query + '&orderBy=LIKED_TIME'
    elif sort_by == 'CREATE_TIME':
        final_query = final_query + '&orderBy=CREATE_TIME'
    elif sort_by == 'UPDATE_TIME':
        final_query = final_query + '&orderBy=UPDATE_TIME'
    elif sort_by == 'LIKES':
        final_query = final_query + '&orderBy=LIKES'
    elif sort_by == 'DOWNLOADS':
        final_query = final_query + '&orderBy=DOWNLOADS'
    elif sort_by == 'DISPLAY_NAME':
        final_query = final_query + '&orderBy=DISPLAY_NAME'
    elif sort_by == 'AUTHOR_NAME':
        final_query = final_query + '&orderBy=AUTHOR_NAME'

    if face_count == '10K':
        final_query = final_query + '&triangleCountMax=10000'
    elif face_count == '50K':
        final_query = final_query + '&triangleCountMin=10000&triangleCountMax=50000'
    elif face_count == '100K':
        final_query = final_query + '&triangleCountMin=50000&triangleCountMax=100000'
    elif face_count == '250K':
        final_query = final_query + "&triangleCountMin=100000&triangleCountMax=250000"
    elif face_count == '250KP':
        final_query = final_query + "&triangleCountMin=250000"

    if category != 'ALL':
        final_query = final_query + '&category={}'.format(category)

    return final_query


def parse_results(r, *args, **kwargs):

    ongoingSearches.discard(r.url)

    icosa_props = get_icosa_props()
    json_data = r.json()

    if 'current' in icosa_props.search_results:
        icosa_props.search_results['current'].clear()
        del icosa_props.search_results['current']

    icosa_props.search_results['current'] = OrderedDict()

    for result in list(json_data.get('assets', [])):

        # Dirty fix to avoid parsing obsolete data
        if 'current' not in icosa_props.search_results:
            return

        asset_id = result['assetId']
        icosa_props.search_results['current'][result['assetId']] = IcosaModel(result)

        if not os.path.exists(os.path.join(Config.ICOSA_THUMB_DIR, asset_id) + '.png'):
            icosa_props.icosa_api.request_thumbnail(result['thumbnail'], asset_id)
        elif asset_id not in icosa_props.custom_icons:
            icosa_props.custom_icons.load(asset_id, os.path.join(Config.ICOSA_THUMB_DIR, "{}.png".format(asset_id)), 'IMAGE')

        # Make a request to get the download_size for own models
        """
        model = icosa_props.search_results['current'][result['assetId']]
        if model.download_size is None:
            api = icosa_props.icosa_api
            def set_download_size(r, *args, **kwargs):
                json_data = r.json()
                print(json_data)
                if 'gltf' in json_data and 'size' in json_data['gltf']:
                    model.download_size = Utils.humanify_size(json_data['gltf']['size'])
            requests_get(Utils.build_download_url(assetId), headers=api.headers, hooks={'response': set_download_size})
        """

    if 'nextPageToken' in json_data and json_data['nextPageToken']:
        current_url = r.url
        # Parse the URL and remove the page_token parameter
        parsed_url = urllib.parse.urlparse(current_url)
        query_params = urllib.parse.parse_qs(parsed_url.query)
        query_params.pop('pageToken', None)
        url_without_page_token = urllib.parse.urlunparse(
            parsed_url._replace(query=urllib.parse.urlencode(query_params, doseq=True)))
        next_page = int(json_data['nextPageToken'])
        icosa_props.icosa_api.next_results_url = f"{url_without_page_token}&pageToken={next_page}"
        # This assumes page tokens are sequential integers
        # Currently true, but might change in the future
        icosa_props.icosa_api.prev_results_url = f"{url_without_page_token}&pageToken={next_page - 1}"
    else:
        icosa_props.icosa_api.next_results_url = None
        icosa_props.icosa_api.prev_results_url = None


def parse_collection_results(r, *args, **kwargs):
    """Parse results when browsing collections (not collection contents)"""
    ongoingSearches.discard(r.url)

    icosa_props = get_icosa_props()
    json_data = r.json()

    if 'current' in icosa_props.search_results:
        icosa_props.search_results['current'].clear()
        del icosa_props.search_results['current']

    icosa_props.search_results['current'] = OrderedDict()

    # Parse collections list
    for result in list(json_data.get('collections', [])):
        # Dirty fix to avoid parsing obsolete data
        if 'current' not in icosa_props.search_results:
            return

        collection = IcosaCollection(result)
        if collection.collection_id:
            icosa_props.search_results['current'][collection.collection_id] = collection

            # Request collection thumbnail if available
            if collection.image_url and collection.thumbnail_path:
                if not os.path.exists(collection.thumbnail_path):
                    thread = ThumbnailCollector(collection.image_url, f"collection_{collection.collection_id}")
                    thread.start()
                elif f"collection_{collection.collection_id}" not in icosa_props.custom_icons:
                    icosa_props.custom_icons.load(
                        f"collection_{collection.collection_id}",
                        collection.thumbnail_path,
                        'IMAGE'
                    )

    # Handle pagination for collections
    if 'nextPageToken' in json_data and json_data['nextPageToken']:
        current_url = r.url
        parsed_url = urllib.parse.urlparse(current_url)
        query_params = urllib.parse.parse_qs(parsed_url.query)
        query_params.pop('pageToken', None)
        url_without_page_token = urllib.parse.urlunparse(
            parsed_url._replace(query=urllib.parse.urlencode(query_params, doseq=True)))
        next_page = int(json_data['nextPageToken'])
        icosa_props.icosa_api.next_results_url = f"{url_without_page_token}&pageToken={next_page}"
        icosa_props.icosa_api.prev_results_url = f"{url_without_page_token}&pageToken={next_page - 1}"
    else:
        icosa_props.icosa_api.next_results_url = None
        icosa_props.icosa_api.prev_results_url = None


def parse_collection_detail(r, *args, **kwargs):
    """Parse results when viewing a specific collection's assets"""
    ongoingSearches.discard(r.url)

    icosa_props = get_icosa_props()
    json_data = r.json()

    if 'current' in icosa_props.search_results:
        icosa_props.search_results['current'].clear()
        del icosa_props.search_results['current']

    icosa_props.search_results['current'] = OrderedDict()

    # Store collection info
    collection = IcosaCollection(json_data)
    icosa_props.current_collection_id = collection.collection_id
    icosa_props.current_collection_name = collection.name
    icosa_props.browsing_collection = True

    # Parse assets within the collection
    for asset_data in collection.assets:
        if 'current' not in icosa_props.search_results:
            return

        asset_id = asset_data.asset_id
        icosa_props.search_results['current'][asset_id] = asset_data

        if not os.path.exists(os.path.join(Config.ICOSA_THUMB_DIR, asset_id) + '.png'):
            # Request thumbnail if we have the thumbnail info
            if asset_data.thumbnail:
                icosa_props.icosa_api.request_thumbnail(asset_data.thumbnail, asset_id)
        elif asset_id not in icosa_props.custom_icons:
            icosa_props.custom_icons.load(
                asset_id,
                os.path.join(Config.ICOSA_THUMB_DIR, "{}.png".format(asset_id)),
                'IMAGE'
            )

    # Collections don't typically have pagination for assets within them
    icosa_props.icosa_api.next_results_url = None
    icosa_props.icosa_api.prev_results_url = None


def parse_user_collections_for_dropdown(r, *args, **kwargs):
    """Parse user collections for the 'Add to Collection' dropdown"""
    if r.status_code != 200:
        return

    icosa_props = get_icosa_props()
    json_data = r.json()

    # Clear and rebuild user_collections
    icosa_props.user_collections.clear()

    # Parse collections list
    for result in list(json_data.get('collections', [])):
        collection = IcosaCollection(result)
        if collection.collection_id:
            icosa_props.user_collections[collection.collection_id] = collection


class ThumbnailCollector(threading.Thread):
    def __init__(self, url, asset_id):
        self.url = url
        self.asset_id = asset_id
        threading.Thread.__init__(self)

    def set_url(self, url):
        self.url = url

    def run(self):
        if not self.url:
            return
        requests_get(self.url, stream=True, hooks={'response': self.handle_thumbnail})

    def handle_thumbnail(self, r, *args, **kwargs):
        if not os.path.exists(Config.ICOSA_THUMB_DIR):
            try:
                os.makedirs(Config.ICOSA_THUMB_DIR)
            except:
                pass
        thumbnail_path = os.path.join(Config.ICOSA_THUMB_DIR, self.asset_id) + '.png'

        with open(thumbnail_path, "wb") as f:
            total_length = r.headers.get('content-length')

            if total_length is None and r.content:
                f.write(r.content)
            else:
                dl = 0
                total_length = int(total_length)
                for data in r.iter_content(chunk_size=4096):
                    dl += len(data)
                    f.write(data)

        thumbnailsProgress.discard(self.asset_id)

        props = get_icosa_props()
        if self.asset_id not in props.custom_icons:
            props.custom_icons.load(self.asset_id, os.path.join(Config.ICOSA_THUMB_DIR, "{}.png".format(self.asset_id)), 'IMAGE')


class LoginModal(bpy.types.Operator):
    """Login into your account"""
    bl_idname = "wm.login_modal"
    bl_label = ""
    bl_options = {'INTERNAL'}

    is_logging: BoolProperty(default=False)
    error: BoolProperty(default=False)
    error_message: StringProperty(default='')

    def execute(self, context):
        return {'FINISHED'}

    # def handle_mail_login(self, r, *args, **kwargs):
    #     browser_props = get_icosa_props()
    #     if r.status_code == 200 and 'access_token' in r.json():
    #         browser_props.icosa_api.access_token = r.json()['access_token']
    #         login_props = get_icosa_login_props()
    #         Cache.save_key('username', login_props.email)
    #         Cache.save_key('access_token', browser_props.icosa_api.access_token)
    #
    #         browser_props.icosa_api.build_headers()
    #         set_login_status('INFO', '')
    #         browser_props.icosa_api.request_user_info()
    #
    #     else:
    #         if 'error_description' in r.json():
    #             set_login_status('ERROR', 'Failed to authenticate: bad login/password')
    #         else:
    #             set_login_status('ERROR', 'Failed to authenticate: bad login/password')
    #             print('Cannot login.\n {}'.format(r.json()))
    #
    #     self.is_logging = False

    def handle_device_login(self, r, *args, **kwargs):
        browser_props = get_icosa_props()
        if r.status_code == 200 and 'access_token' in r.json():
            browser_props.icosa_api.access_token = r.json()['access_token']
            login_props = get_icosa_login_props()
            Cache.save_key('access_token', browser_props.icosa_api.access_token)

            browser_props.icosa_api.build_headers()
            set_login_status('INFO', '')
            browser_props.icosa_api.request_user_info()

        else:
            set_login_status(f'ERROR', f'Device code failed: {r.status_code} {r.text}')
            print('Cannot login.\n {}'.format(r.json()))

        self.is_logging = False

    def handle_token_login(self, api_token):
        browser_props = get_icosa_props()
        browser_props.icosa_api.api_token = api_token
        login_props = get_icosa_login_props()
        Cache.save_key('api_token', login_props.api_token)

        browser_props.icosa_api.build_headers()
        set_login_status('INFO', '')
        browser_props.icosa_api.request_user_info()
        self.is_logging = False

    def modal(self, context, event):
        if self.error:
            self.error = False
            set_login_status('ERROR', 'Modal: {}'.format(self.error_message))
            return {"FINISHED"}

        if self.is_logging:
            set_login_status('FILE_REFRESH', 'Logging in to your Icosa Gallery account...')
            return {'RUNNING_MODAL'}
        else:
            return {'FINISHED'}

    def invoke(self, context, event):
        self.is_logging = True
        try:
            context.window_manager.modal_handler_add(self)
            login_props = get_icosa_login_props()

            # if login_props.use_mail:
            #     data = {
            #         'grant_type': 'password',
            #         # 'client_id': Config.CLIENTID,
            #         'username': login_props.email,
            #         'password': login_props.password,
            #     }
            #     requests.post(Config.ICOSA_EMAIL_AUTH, data=data, hooks={'response': self.handle_mail_login})

            if login_props.use_device_code:
                url = f"{Config.ICOSA_DEVICE_AUTH}?device_code={login_props.device_code}"
                requests.post(url, hooks={'response': self.handle_device_login})

            else:
                self.handle_token_login(login_props.api_token)
        except Exception as e:
            self.error = True
            self.error_message = str(e)

        return {'RUNNING_MODAL'}


class ImportModalOperator(bpy.types.Operator):
    """Imports the selected model into Blender"""
    bl_idname = "wm.import_modal"
    bl_label = "Import 3d model to Icosa Gallery"
    bl_options = {'INTERNAL'}

    model_path: StringProperty()
    asset_id: StringProperty()
    title: StringProperty()

    def execute(self, context):
        print('IMPORT')
        return {'FINISHED'}

    def modal(self, context, event):
        if bpy.context.scene.render.engine not in ["CYCLES", "BLENDER_EEVEE_NEXT", "BLENDER_EEVEE"]:
            try:
                bpy.context.scene.render.engine = "BLENDER_EEVEE_NEXT"
            except TypeError:
                bpy.context.scene.render.engine = "BLENDER_EEVEE"
        try:
            old_objects = [o.name for o in bpy.data.objects]  # Get the current objects in order to find the new node hierarchy

            # Blender doesn't support uv channels with 3 or 4 components
            # Legacy Tilt files from Poly are using 3 or 4 components for uv channels
            # If we prepend "_" to those channels, Blender will treat them as custom channels
            is_gltf = self.model_path.lower().endswith('.gltf') or self.model_path.lower().endswith('.glb')
            if is_gltf:
                with open(self.model_path, 'r') as f:
                    asset_json = json.load(f)
                if "GOOGLE_tilt_brush_techniques" in asset_json["extensions"]:
                    for mesh in asset_json["meshes"]:
                        for primitive in mesh["primitives"]:
                            # Rename the key "TEX_COORD_0" to "_TEXCOORD_0"
                            if "TEXCOORD_0" in primitive["attributes"]:
                                primitive["attributes"]["_TEXCOORD_0"] = primitive["attributes"].pop("TEXCOORD_0")
                            if "TEXCOORD_0" in primitive["attributes"]:
                                primitive["attributes"]["_TEXCOORD_1"] = primitive["attributes"].pop("TEXCOORD_0")

                    with open(self.model_path, 'w') as f:
                        json.dump(asset_json, f, indent=4)
                # Import the model
                bpy.ops.import_scene.gltf(filepath=self.model_path)
                imported_objects = [o for o in bpy.data.objects if o.name not in old_objects]
                # Swap materials from library if configured
                swap_materials_from_library(imported_objects, self.asset_id)
                set_import_status('')
                Utils.clean_downloaded_model_dir(self.asset_id)
                Utils.clean_node_hierarchy(imported_objects, self.title)
            else:
                bpy.ops.wm.obj_import(filepath=self.model_path, use_split_groups=True)
                imported_objects = [o for o in bpy.data.objects if o.name not in old_objects]

                # Create a parent EMPTY object for all the split groups
                parent_empty = bpy.data.objects.new(self.title, None)
                bpy.context.collection.objects.link(parent_empty)
                for obj in imported_objects:
                    obj.parent = parent_empty

                set_import_status('')
                Utils.clean_downloaded_model_dir(self.asset_id)
                Utils.clean_node_hierarchy([parent_empty] + imported_objects, self.title)

            return {'FINISHED'}

        except Exception:
            import traceback
            print(traceback.format_exc())
            set_import_status('')
            return {'FINISHED'}

    def invoke(self, context, event):
        context.window_manager.modal_handler_add(self)
        set_import_status('Importing...')
        return {'RUNNING_MODAL'}


class GetRequestThread(threading.Thread):
    def __init__(self, url, callback, headers={}):
        self.url = url
        self.callback = callback
        self.headers = headers
        threading.Thread.__init__(self)

    def run(self):
        requests_get(self.url, headers=self.headers, hooks={'response': self.callback})


class PostRequestThread(threading.Thread):
    def __init__(self, url, data, callback, headers={}):
        self.url = url
        self.data = data
        self.callback = callback
        self.headers = headers
        threading.Thread.__init__(self)

    def run(self):
        requests.post(self.url, json=self.data, headers=self.headers, hooks={'response': self.callback})


class PutRequestThread(threading.Thread):
    def __init__(self, url, data, callback, headers={}):
        self.url = url
        self.data = data
        self.callback = callback
        self.headers = headers
        threading.Thread.__init__(self)

    def run(self):
        requests.put(self.url, json=self.data, headers=self.headers, hooks={'response': self.callback})


class PatchRequestThread(threading.Thread):
    def __init__(self, url, data, callback, headers={}):
        self.url = url
        self.data = data
        self.callback = callback
        self.headers = headers
        threading.Thread.__init__(self)

    def run(self):
        requests.patch(self.url, json=self.data, headers=self.headers, hooks={'response': self.callback})


class View3DPanel:
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'TOOLS' if bpy.app.version < (2, 80, 0) else 'UI'
    bl_category = 'Icosa Gallery'
    bl_context = 'objectmode'


class IcosaPanel(View3DPanel, bpy.types.Panel):
    bl_options = {'DEFAULT_CLOSED'}
    bl_idname = "VIEW3D_PT_icosa_about"
    bl_label = "About"

    @classmethod
    def poll(cls, context):
        return (context.scene is not None)

    def draw(self, context):

        icosa_props = get_icosa_props()

        if icosa_props.is_latest_version == 1:
            self.bl_label = "Icosa Gallery plugin v{} (up-to-date)".format(PLUGIN_VERSION)
        elif icosa_props.is_latest_version == 0:
            self.bl_label = "Icosa Gallery plugin v{} (outdated)".format(PLUGIN_VERSION)
            self.layout.operator('wm.icosa_new_version', text='New version available', icon='ERROR')
        elif icosa_props.is_latest_version == -2:
            self.bl_label = "Icosa Gallery plugin v{}".format(PLUGIN_VERSION)

        # External links
        #doc_ui = self.layout.row()
        self.layout.operator('wm.icosa_help', text='Documentation', icon='QUESTION')
        self.layout.operator('wm.icosa_report_issue', text='Report an issue', icon='ERROR')
        self.layout.label(text="Download folder:")
        self.layout.label(text="  " + Config.ICOSA_TEMP_DIR)


class LoginPanel(View3DPanel, bpy.types.Panel):
    bl_idname = "VIEW3D_PT_icosa_login"
    bl_label = "Log in"

    is_logged = BoolProperty()

    def draw(self, context):
        global is_plugin_enabled
        if not is_plugin_enabled:
            self.layout.operator('wm.icosa_enable', text='Activate add-on', icon="LINKED").enable = True
        else:
            # LOGIN
            icosa_login = get_icosa_login_props()
            layout = self.layout.box().column(align=True)
            layout.enabled = get_plugin_enabled()
            if icosa_login.icosa_api.is_user_logged():
                login_row = layout.row()
                login_row.label(text='Logged in as {}'.format(icosa_login.icosa_api.get_user_info()))
                login_row.operator('wm.icosa_login', text='Logout', icon='DISCLOSURE_TRI_RIGHT').authenticate = False
                if icosa_login.status:
                    layout.prop(icosa_login, 'status', icon=icosa_login.status_type)
            else:
                layout.label(text="Login to your Icosa Gallery account", icon='INFO')
                ops_row = layout.row()
                ops_row.operator('wm.icosa_signup', text='Create an account', icon='PLUS')

                # Disabled for now
                # layout.prop(icosa_login, "use_mail")

                # The only option so no need for a checkbox
                # layout.prop(icosa_login, "use_device_code")

                if icosa_login.use_mail:
                    layout.prop(icosa_login, "email")
                    layout.prop(icosa_login, "password")
                elif icosa_login.use_device_code:
                    ops_row = layout.row()
                    ops_row.operator('wm.icosa_get_device_code', text='Get a device code', icon='PLUS')
                    layout.prop(icosa_login, "device_code")
                else:
                    layout.prop(icosa_login, "api_token")
                login_icon = "LINKED" if bpy.app.version < (2, 80, 0) else "USER"
                ops_row = layout.row()
                ops_row.operator('wm.icosa_login', text='Log in', icon=login_icon).authenticate = True
                if icosa_login.status:
                    layout.prop(icosa_login, 'status', icon=icosa_login.status_type)


class Model:
    def __init__(self, _asset_id):
        self.asset_id = _asset_id
        self.download_size = 0


class IcosaBrowse(View3DPanel, bpy.types.Panel):
    bl_idname = "VIEW3D_PT_icosa_browse"
    bl_label = "Import"

    asset_id = ''
    label = "Search results"

    def draw_search(self, layout, context):
        prop = get_icosa_props()
        props = get_icosa_props_proxy()
        icosa_api = prop.icosa_api

        # Add an option to import from url or assetId
        col = layout.box().column(align=True)
        row = col.row()
        row.prop(prop, "manualImportBoolean")

        if prop.manualImportBoolean:
            row = col.row()
            row.prop(prop, "manualImportPath")
        
        else:
            col = layout.box().column(align=True)
            ro = col.row()
            ro.label(text="Search")
            domain_col = ro.column()
            domain_col.scale_x = 1.5
            domain_col.enabled = icosa_api.is_user_logged()
            domain_col.prop(props, "search_domain")

            ro = col.row()
            ro.scale_y = 1.25
            ro.prop(props, "query")
            ro.operator("wm.icosa_search", text="", icon='VIEWZOOM')

            # Display a collapsible box for filters (not shown for collection browsing)
            if prop.search_domain not in ("COLLECTIONS", "OWN_COLLECTIONS"):
                col = layout.box().column(align=True)
                col.enabled = True
                row = col.row()
                row.prop(props, "expanded_filters", icon="TRIA_DOWN" if props.expanded_filters else "TRIA_RIGHT", icon_only=True, emboss=False)
                row.label(text="Search filters")
                if props.expanded_filters:
                    col.separator()
                    col.prop(props, "categories")
                    col.prop(props, "sort_by")
                    col.prop(props, "face_count")
                    row = col.row()
                    row.prop(props, "curated")
                    row.prop(props, "include_tiltbrush")

        pprops = get_icosa_props()

    def draw_results(self, layout, context):

        props = get_icosa_props()

        # Show create collection form when viewing own collections
        if props.search_domain == "OWN_COLLECTIONS" and not props.browsing_collection:
            draw_create_collection_form(layout, context)

        col = layout.box().column(align=True)

        if not props.manualImportBoolean:

            # Show back button if browsing a collection
            if props.browsing_collection:
                back_row = col.row()
                back_row.operator("wm.icosa_back_to_collections", text="Back to Collections", icon='BACK')
                col.separator()
                col.label(text=f"Collection: {props.current_collection_name}", icon='OUTLINER_COLLECTION')

            #results = layout.column(align=True)
            col.label(text=self.label)

            model = None

            result_pages_ops = col.row()
            if props.icosa_api.prev_results_url:
                result_pages_ops.operator("wm.icosa_search_prev", text="Previous page", icon='FRAME_PREV')

            if props.icosa_api.next_results_url:
                result_pages_ops.operator("wm.icosa_search_next", text="Next page", icon='FRAME_NEXT')

            #result_label = 'Click below to see more results'
            #col.label(text=result_label, icon='INFO')
            try:
                col.template_icon_view(bpy.context.window_manager, 'result_previews', show_labels=True, scale=8)
            except Exception:
                print('ResultsPanel: Failed to display results')
                pass

            if 'current' not in props.search_results or not len(props.search_results['current']):
                self.label = 'No results'
                return
            else:
                if props.browsing_collection:
                    self.label = "Assets in collection"
                elif props.search_domain in ("COLLECTIONS", "OWN_COLLECTIONS"):
                    self.label = "Collections"
                else:
                    self.label = "Search results"

            if "current" in props.search_results:

                if bpy.context.window_manager.result_previews not in props.search_results['current']:
                    return

                item = props.search_results['current'][bpy.context.window_manager.result_previews]

                if not item:
                    return

                # Handle both collections and models
                if isinstance(item, IcosaCollection):
                    # It's a collection
                    if self.asset_id != item.collection_id:
                        self.asset_id = item.collection_id

                    draw_collection_info(col, item, context)
                else:
                    # It's a model
                    if self.asset_id != item.asset_id:
                        self.asset_id = item.asset_id

                        if not item.info_requested:
                            # TODO
                            # props.icosa_api.request_model_info(item.asset_id)
                            item.info_requested = True

                    draw_model_info(col, item, context)
                    draw_import_button(col, item, context)
                    draw_add_to_collection_button(col, item, context)
        else:
            asset_id = ""
            if "icosa.gallery" in props.manualImportPath:
                asset_id = props.manualImportPath[-32:]
            m = Model(asset_id)
            draw_import_button(col, m, context)

    def draw(self, context):
        self.layout.enabled = get_plugin_enabled()
        self.draw_search(self.layout, context)
        self.draw_results(self.layout, context)

    def invoke(self, context, event):
        wm = context.window_manager
        return wm.invoke_props_dialog(self, width=900, height=850)


class IcosaExportPanel(View3DPanel, bpy.types.Panel):
    #bl_idname = "wm.icosa_export" if bpy.app.version == (2, 79, 0) else "VIEW3D_PT_icosa_export"
    bl_options = {'DEFAULT_CLOSED'}
    bl_label = "Export"
    bl_idname = "VIEW3D_PT_icosa_export"

    def draw(self, context):

        api = get_icosa_props().icosa_api
        self.layout.enabled = get_plugin_enabled() and api.is_user_logged()

        wm = context.window_manager
        props = wm.icosa_export

        layout = self.layout

        # Selection only
        layout.prop(props, "selection")

        # Upload button
        row = layout.row()
        row.scale_y = 2.0
        upload_label = "Upload"
        upload_icon  = "EXPORT"
        upload_enabled = api.is_user_logged() and bpy.context.mode == 'OBJECT'
        if not upload_enabled:
            if not api.is_user_logged():
                upload_label = "Log in to upload models"
            elif bpy.context.mode != 'OBJECT':
                upload_label = "Export is only available in object mode"
        if sf_state.uploading:
            upload_label = "Uploading %s" % sf_state.size_label
            upload_icon  = "SORTTIME"
        row.operator("wm.icosa_export", icon=upload_icon, text=upload_label)

        publish_url = sf_state.publish_url
        if publish_url:
            layout.operator("wm.url_open", text="Edit or Publish", icon='URL').url = publish_url


class IcosaLogger(bpy.types.Operator):
    """Log in / out your Icosa Gallery account"""
    bl_idname = 'wm.icosa_login'
    bl_label = 'Icosa Gallery Login'
    bl_options = {'INTERNAL'}

    authenticate: BoolProperty(default=True)

    def execute(self, context):
        set_login_status('FILE_REFRESH', 'Login to your Icosa Gallery account...')
        wm = context.window_manager
        if self.authenticate:
            wm.icosa_browser.icosa_api.login(wm.icosa_api.email, wm.icosa_api.password, wm.icosa_api.api_token)
        else:
            wm.icosa_browser.icosa_api.logout()
            wm.icosa_api.password = ''
            wm.icosa_api.last_password = "default"
            set_login_status('FILE_REFRESH', '')
        return {'FINISHED'}


class IcosaModel:
    def __init__(self, json_data):
        self.title = str(json_data['displayName'])
        self.author = json_data['authorName']
        self.username = json_data['authorId']
        self.asset_id = json_data['assetId']
        self.face_count = json_data['triangleCount']
        self.license = json_data['license']
        self.download_url = None
        self.zip_archive_url = None
        self.resource_urls = []
        self.thumbnail_path = os.path.join(Config.ICOSA_THUMB_DIR, '{}.png'.format(self.asset_id))
        self.thumbnail = json_data.get('thumbnail', None)  # Store thumbnail info from API

        is_blocks = False
        for fmt in json_data["formats"]:
            if fmt["formatType"] == "BLOCKS":
                is_blocks = True

        def is_gltf(f) -> bool:
            return f["formatType"] == "GLB" or f["formatType"] == "GLTF2"
        def is_obj(f) -> bool:
            return f["formatType"] == "OBJ" or f["formatType"] == "OBJ_NGON"

        # Separate formats into preferred and non-preferred
        preferred_formats = []
        non_preferred_formats = []
        for fmt in json_data["formats"]:
            if fmt.get("isPreferredForDownload", False):
                preferred_formats.append(fmt)
            else:
                non_preferred_formats.append(fmt)

        # Try preferred formats first, fall back to non-preferred
        formats_to_try = [preferred_formats, non_preferred_formats]

        valid_formats = []
        for format_list in formats_to_try:
            for fmt in format_list:
                # Hacky logic because Blocks gltfs don't have a proper mesh hierarchy
                if (is_blocks and is_obj(fmt)) or (not is_blocks and is_gltf(fmt)):
                    valid_formats.append(fmt)
            # If we found valid formats in this list (preferred or non-preferred), use them
            if valid_formats:
                break

        # The gallery marks no .tilt as preferred if it shouldn't be downloaded, such as for "no derivatives" licenses
        can_download_tilt = any(fmt["formatType"] == "TILT" for fmt in preferred_formats)
        self.tilt_urls = [
            fmt["root"]["url"] for fmt in preferred_formats + non_preferred_formats
            if can_download_tilt and fmt["formatType"] == "TILT" and fmt.get("root")
        ]
        # The archive is slow and often unavailable, so only use it if there's nothing else
        self.tilt_urls.sort(key=lambda url: "web.archive.org" in url)
        self.has_model_format = bool(valid_formats)

        # Now pick the best format available based on role
        best_format = valid_formats[0] if valid_formats else {"root": {"url": None}}

        if "zip_archive_url" in best_format:
            # TODO Remove this kludge after https://github.com/icosa-foundation/icosa-gallery/issues/164 is resolved
            if best_format["zip_archive_url"].startswith("https://poly.googleusercontent.com"):
                best_format["zip_archive_url"] = "https://web.archive.org/web/" + best_format["zip_archive_url"]
            self.zip_archive_url = best_format["zip_archive_url"]
        self.download_url = best_format["root"]["url"]
        if "resources" in best_format:
            for resource in best_format["resources"]:
                self.resource_urls.append(resource["url"])



        # TODO: Get download size
        self.download_size = None
        # if 'archives' in json_data and  'gltf' in json_data['archives']:
        #     if 'size' in json_data['archives']['gltf'] and json_data['archives']['gltf']['size']:
        #         self.download_size = Utils.humanify_size(json_data['archives']['gltf']['size'])
        # else:
        #     self.download_size = None

        self.info_requested = True  # We no longer need to request the model info
        self.time_url_requested = None
        self.url_expires = None


class IcosaCollection:
    def __init__(self, json_data):
        self.name = str(json_data['name'])
        self.description = json_data.get('description', '')
        self.collection_id = json_data['url'].split('/')[-1] if 'url' in json_data else None
        self.url = json_data.get('url', '')
        self.visibility = json_data.get('visibility', 'PUBLIC')
        self.image_url = json_data.get('imageUrl', None)
        self.create_time = json_data.get('createTime', None)
        self.update_time = json_data.get('updateTime', None)
        self.assets = []

        # Process assets if included in response
        if 'assets' in json_data and json_data['assets']:
            for asset_data in json_data['assets']:
                try:
                    model = IcosaModel(asset_data)
                    self.assets.append(model)
                except Exception as e:
                    print(f"Error parsing asset in collection: {e}")

        # Generate thumbnail path
        if self.collection_id:
            self.thumbnail_path = os.path.join(Config.ICOSA_THUMB_DIR, 'collection_{}.png'.format(self.collection_id))
        else:
            self.thumbnail_path = None


def ShowMessage(icon="INFO", title="Info", message="Information"):
    def draw(self, context):
        self.layout.label(text=message)
    print("\n{}: {}".format(icon, message))
    bpy.context.window_manager.popup_menu(draw, title = title, icon = icon)


class IcosaDownloadModel(bpy.types.Operator):
    """Import the selected model"""
    bl_idname = "wm.icosa_download"
    bl_label = "Downloading"
    bl_options = {'INTERNAL'}

    asset_id: bpy.props.StringProperty(name="assetId")

    def execute(self, context):
        icosa_api = context.window_manager.icosa_browser.icosa_api
        icosa_api.download_model(self.asset_id)
        return {'FINISHED'}


class IcosaImportTilt(bpy.types.Operator):
    """Import the original sketch with the options below, using the Open Brush Importer add-on"""
    bl_idname = "wm.icosa_import_tilt"
    bl_label = "Import sketch (.tilt)"
    bl_options = {'INTERNAL', 'UNDO'}

    asset_id: bpy.props.StringProperty(name="assetId")

    @classmethod
    def poll(cls, context):
        return context.mode == 'OBJECT' and has_tilt_importer() and tilt_import_progress is None

    def start(self):
        model = get_icosa_model(self.asset_id)
        if model is None or not model.tilt_urls:
            self.report({'ERROR'}, "This asset has no .tilt file")
            return False
        self.urls = model.tilt_urls
        self.folder = tempfile.mkdtemp(prefix="icosa_tilt_")
        # The importer names the sketch after its file
        name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", model.title)[:60].strip(" .") or model.asset_id
        self.path = os.path.join(self.folder, f"{name}.tilt")
        return True

    def execute(self, context):
        """Import without progress, for scripts"""
        if not self.start():
            return {'CANCELLED'}
        try:
            download_tilt(self.urls, self.path)
            steps = context.window_manager.open_brush_tilt.import_steps(context, self.path)
            while True:
                next(steps)
        except StopIteration as e:
            report, message = e.value
            self.report({report}, message)
            return {'FINISHED'}
        except (OSError, RuntimeError) as e:
            self.report({'ERROR'}, str(e))
            return {'CANCELLED'}
        finally:
            shutil.rmtree(self.folder, ignore_errors=True)

    def invoke(self, context, event):
        if not self.start():
            return {'CANCELLED'}
        self.steps = None
        self.cancelled = False
        self.error = None
        self.downloaded = (0, 0)
        self.thread = threading.Thread(target=self.download, daemon=True)
        self.thread.start()
        self.timer = context.window_manager.event_timer_add(0.05, window=context.window)
        context.window_manager.modal_handler_add(self)
        self.show_progress(context, "Downloading", 0)
        return {'RUNNING_MODAL'}

    def download(self):
        """Runs in a thread, so it can't use bpy"""
        def on_progress(done, total):
            self.downloaded = done, total
            if self.cancelled:
                raise DownloadCancelled

        try:
            download_tilt(self.urls, self.path, on_progress)
        except DownloadCancelled:
            pass
        except Exception as e:
            self.error = str(e)
        if self.cancelled:
            shutil.rmtree(self.folder, ignore_errors=True)

    def modal(self, context, event):
        if event.type == 'ESC' and event.value == 'PRESS':
            self.report({'INFO'}, "Import cancelled")
            return self.stop(context, {'CANCELLED'})
        if event.type != 'TIMER':
            # Allow looking around, but not changing the scene
            looking = event.type in {'MIDDLEMOUSE', 'WHEELUPMOUSE', 'WHEELDOWNMOUSE', 'MOUSEMOVE'}
            return {'PASS_THROUGH'} if looking else {'RUNNING_MODAL'}

        if self.steps is None:
            if self.thread.is_alive():
                done, total = self.downloaded
                size = f" {done / 1e6:.1f} MB" if done else ""
                self.show_progress(context, f"Downloading{size}", done / total if total else 0)
                return {'RUNNING_MODAL'}
            if self.error:
                self.report({'ERROR'}, self.error)
                return self.stop(context, {'CANCELLED'})
            self.steps = context.window_manager.open_brush_tilt.import_steps(context, self.path)
            # Show this before reading the file, which can take a moment
            self.show_progress(context, "Building brushes", 0)
            return {'RUNNING_MODAL'}

        try:
            end = time.monotonic() + 0.1
            while time.monotonic() < end:
                factor = next(self.steps)
            self.show_progress(context, f"Building brushes {factor:.0%}", factor)
            return {'RUNNING_MODAL'}
        except StopIteration as e:
            report, message = e.value
            self.report({report}, message)
            return self.stop(context, {'FINISHED'})
        except Exception as e:
            if not isinstance(e, RuntimeError):
                import traceback
                traceback.print_exc()
            self.report({'ERROR'}, str(e))
            return self.stop(context, {'CANCELLED'})

    def show_progress(self, context, text, factor):
        global tilt_import_progress
        tilt_import_progress = (text, factor)
        self.redraw(context)

    def stop(self, context, result):
        global tilt_import_progress
        tilt_import_progress = None
        self.cancelled = True
        if self.steps is not None:
            self.steps.close()
        # While it's running, the download thread removes the folder itself
        if not self.thread.is_alive():
            shutil.rmtree(self.folder, ignore_errors=True)
        context.window_manager.event_timer_remove(self.timer)
        self.redraw(context)
        return result

    def redraw(self, context):
        for window in context.window_manager.windows:
            for area in window.screen.areas:
                if area.type == 'VIEW_3D':
                    area.tag_redraw()


class ViewOnIcosaGallery(bpy.types.Operator):
    """Upload your model to Icosa Gallery"""
    bl_idname = "wm.icosa_view"
    bl_label = "View the model on Icosa Gallery"
    bl_options = {'INTERNAL'}

    asset_id: bpy.props.StringProperty(name="assetId")

    def execute(self, context):
        import webbrowser
        webbrowser.open('{}/view/{}'.format(Config.ICOSA_URL, self.asset_id))
        return {'FINISHED'}


def clear_search():
    icosa_props = get_icosa_props()
    icosa_props.has_loaded_thumbnails = False
    icosa_props.search_results.clear()
    icosa_props.custom_icons.clear()
    bpy.data.window_managers['WinMan']['result_previews'] = 0


class IcosaSearch(bpy.types.Operator):
    """Send a search query to Icosa Gallery
    Searches on the selected domain (all site or own models)
    and takes into accounts various search filters"""
    bl_idname = "wm.icosa_search"
    bl_label = "Search Icosa Gallery"
    bl_options = {'INTERNAL'}

    def execute(self, context):
        # prepare request for search
        clear_search()
        icosa_props = get_icosa_props()
        icosa_props.icosa_api.prev_results_url = None
        icosa_props.icosa_api.next_results_url = None
        icosa_props.browsing_collection = False  # Reset collection browsing state
        icosa_props.current_collection_id = ""
        icosa_props.current_collection_name = ""

        # Use appropriate parser based on search domain
        if icosa_props.search_domain in ("COLLECTIONS", "OWN_COLLECTIONS"):
            # Searching for collections
            final_query = build_search_request(icosa_props.query, False, False, 'ANY', 'ALL', icosa_props.sort_by)
            icosa_props.icosa_api.search(final_query, parse_collection_results)
        else:
            # Searching for assets
            final_query = build_search_request(icosa_props.query, icosa_props.curated, icosa_props.include_tiltbrush, icosa_props.face_count, icosa_props.categories, icosa_props.sort_by)
            icosa_props.icosa_api.search(final_query, parse_results)
        return {'FINISHED'}


class IcosaSearchNextResults(bpy.types.Operator):
    """Loads the next batch of 24 models from the search results"""
    bl_idname = "wm.icosa_search_next"
    bl_label = "Search Icosa Gallery"
    bl_options = {'INTERNAL'}

    def execute(self, context):
        # prepare request for search
        clear_search()
        icosa_api = get_icosa_props().icosa_api
        icosa_api.search_cursor(icosa_api.next_results_url, parse_results)
        return {'FINISHED'}


class IcosaSearchPreviousResults(bpy.types.Operator):
    """Loads the previous batch of 24 models from the search results"""
    bl_idname = "wm.icosa_search_prev"
    bl_label = "Search Icosa Gallery"
    bl_options = {'INTERNAL'}

    def execute(self, context):
        # prepare request for search
        clear_search()
        icosa_api = get_icosa_props().icosa_api
        icosa_api.search_cursor(icosa_api.prev_results_url, parse_results)
        return {'FINISHED'}

class IcosaBrowseCollection(bpy.types.Operator):
    """Browse assets within a collection"""
    bl_idname = "wm.icosa_browse_collection"
    bl_label = "Browse Collection"
    bl_options = {'INTERNAL'}

    collection_id: bpy.props.StringProperty(name="collectionId")

    def execute(self, context):
        clear_search()
        icosa_props = get_icosa_props()
        icosa_props.icosa_api.prev_results_url = None
        icosa_props.icosa_api.next_results_url = None
        icosa_props.icosa_api.browse_collection(self.collection_id, parse_collection_detail)
        return {'FINISHED'}


class IcosaBackToCollections(bpy.types.Operator):
    """Go back to browsing collections"""
    bl_idname = "wm.icosa_back_to_collections"
    bl_label = "Back to Collections"
    bl_options = {'INTERNAL'}

    def execute(self, context):
        # Trigger a new search to go back to collections list
        bpy.ops.wm.icosa_search('EXEC_DEFAULT')
        return {'FINISHED'}


class IcosaCreateCollection(bpy.types.Operator):
    """Create a new collection"""
    bl_idname = "wm.icosa_create_collection"
    bl_label = "Create Collection"
    bl_options = {'INTERNAL'}

    def execute(self, context):
        icosa_props = get_icosa_props()

        # Validate inputs
        if not icosa_props.new_collection_name:
            ShowMessage("ERROR", "Collection name required", "Please enter a name for the collection")
            return {'CANCELLED'}

        # Create the collection
        icosa_props.icosa_api.create_collection(
            icosa_props.new_collection_name,
            icosa_props.new_collection_description,
            icosa_props.new_collection_visibility,
            self.handle_create_collection
        )

        return {'FINISHED'}

    def handle_create_collection(self, r, *args, **kwargs):
        if r.status_code == 200 or r.status_code == 201:
            icosa_props = get_icosa_props()
            json_data = r.json()
            collection_name = json_data.get('name', 'Unknown')

            print(f"Collection '{collection_name}' was created successfully")

            # Clear the form
            icosa_props.new_collection_name = ""
            icosa_props.new_collection_description = ""
            icosa_props.new_collection_visibility = 'PUBLIC'

            # Schedule refresh and success message on main thread
            def refresh_and_notify():
                icosa_props = get_icosa_props()
                if icosa_props.search_domain in ("COLLECTIONS", "OWN_COLLECTIONS"):
                    bpy.ops.wm.icosa_search('EXEC_DEFAULT')
                ShowMessage("INFO", "Success", f"Collection '{collection_name}' was created successfully")
                return None  # Don't repeat the timer

            bpy.app.timers.register(refresh_and_notify, first_interval=0.1)
        else:
            error_msg = r.text
            try:
                json_data = r.json()
                error_msg = json_data.get('error', {}).get('message', r.text)
            except:
                pass
            print(f"Failed to create collection: {r.status_code} - {error_msg}")

            # Schedule error message on main thread
            def show_error():
                ShowMessage("ERROR", "Failed to create collection", f"{r.status_code} - {error_msg}")
                return None  # Don't repeat the timer

            bpy.app.timers.register(show_error, first_interval=0.1)


class IcosaAddAssetToCollection(bpy.types.Operator):
    """Add the current asset to a collection"""
    bl_idname = "wm.icosa_add_asset_to_collection"
    bl_label = "Add to Collection"
    bl_options = {'INTERNAL'}

    collection_id: bpy.props.StringProperty(name="collectionId")
    asset_id: bpy.props.StringProperty(name="assetId")

    def execute(self, context):
        icosa_props = get_icosa_props()

        if not self.collection_id or not self.asset_id:
            ShowMessage("ERROR", "Invalid parameters", "Collection ID and Asset ID are required")
            return {'CANCELLED'}

        # Add the asset to the collection
        icosa_props.icosa_api.add_asset_to_collection(
            self.collection_id,
            self.asset_id,
            self.handle_add_asset
        )

        return {'FINISHED'}

    def handle_add_asset(self, r, *args, **kwargs):
        if r.status_code == 200 or r.status_code == 201:
            print("Asset was added to the collection successfully")

            # Schedule success message on main thread
            def show_success():
                ShowMessage("INFO", "Success", "Asset was added to the collection successfully")
                return None  # Don't repeat the timer

            bpy.app.timers.register(show_success, first_interval=0.1)
        else:
            error_msg = r.text
            try:
                json_data = r.json()
                error_msg = json_data.get('error', {}).get('message', r.text)
            except:
                pass
            print(f"Failed to add asset to collection: {r.status_code} - {error_msg}")

            # Schedule error message on main thread
            def show_error():
                ShowMessage("ERROR", "Failed to add asset", f"{r.status_code} - {error_msg}")
                return None  # Don't repeat the timer

            bpy.app.timers.register(show_error, first_interval=0.1)


class IcosaCreateCollectionWithAsset(bpy.types.Operator):
    """Create a new collection and add this asset to it"""
    bl_idname = "wm.icosa_create_collection_with_asset"
    bl_label = "Create Collection & Add Asset"
    bl_options = {'INTERNAL'}

    asset_id: bpy.props.StringProperty(name="assetId")

    # Collection properties for the dialog
    collection_name: bpy.props.StringProperty(
        name="Name",
        description="Name of the new collection",
        default="",
        maxlen=100
    )
    collection_description: bpy.props.StringProperty(
        name="Description",
        description="Description of the new collection",
        default="",
        maxlen=500
    )
    collection_visibility: bpy.props.EnumProperty(
        name="Visibility",
        items=[
            ('PUBLIC', 'Public', 'Collection is visible to everyone'),
            ('UNLISTED', 'Unlisted', 'Collection is accessible via link only'),
            ('PRIVATE', 'Private', 'Collection is only visible to you')
        ],
        description="Who can view this collection",
        default='PUBLIC'
    )

    def invoke(self, context, event):
        wm = context.window_manager
        return wm.invoke_props_dialog(self, width=400)

    def draw(self, context):
        layout = self.layout
        layout.prop(self, "collection_name")
        layout.prop(self, "collection_description")
        layout.prop(self, "collection_visibility")

    def execute(self, context):
        icosa_props = get_icosa_props()

        # Validate inputs
        if not self.collection_name:
            ShowMessage("ERROR", "Collection name required", "Please enter a name for the collection")
            return {'CANCELLED'}

        if not self.asset_id:
            ShowMessage("ERROR", "Invalid asset", "Asset ID is required")
            return {'CANCELLED'}

        # Create the collection with the asset
        url = Config.BASE_COLLECTIONS_OWN
        data = {
            'name': self.collection_name,
            'description': self.collection_description,
            'visibility': self.collection_visibility,
            'asset_url': [self.asset_id]
        }
        headers = icosa_props.icosa_api.headers.copy()
        headers['Content-Type'] = 'application/json'
        thread = PostRequestThread(url, data, self.handle_create_collection_with_asset, headers)
        thread.start()

        return {'FINISHED'}

    def handle_create_collection_with_asset(self, r, *args, **kwargs):
        if r.status_code == 200 or r.status_code == 201:
            json_data = r.json()
            collection_name = json_data.get('name', 'Unknown')

            print(f"Collection '{collection_name}' was created with asset successfully")

            # Schedule success message on main thread
            def show_success():
                ShowMessage("INFO", "Success", f"Collection '{collection_name}' was created and asset was added")
                # Refresh user collections cache
                icosa_props = get_icosa_props()
                icosa_props.icosa_api.fetch_user_collections(parse_user_collections_for_dropdown)
                return None  # Don't repeat the timer

            bpy.app.timers.register(show_success, first_interval=0.1)
        else:
            error_msg = r.text
            try:
                json_data = r.json()
                error_msg = json_data.get('error', {}).get('message', r.text)
            except:
                pass
            print(f"Failed to create collection with asset: {r.status_code} - {error_msg}")

            # Schedule error message on main thread
            def show_error():
                ShowMessage("ERROR", "Failed to create collection", f"{r.status_code} - {error_msg}")
                return None  # Don't repeat the timer

            bpy.app.timers.register(show_error, first_interval=0.1)


class IcosaCreateAccount(bpy.types.Operator):
    """Create an account on icosa.gallery"""
    bl_idname = "wm.icosa_signup"
    bl_label = "Icosa Gallery"
    bl_options = {'INTERNAL'}

    def execute(self, context):
        import webbrowser
        webbrowser.open(Config.ICOSA_SIGNUP)
        return {'FINISHED'}

class IcosaGetDeviceCode(bpy.types.Operator):
    """Get a device code from icosa.gallery"""
    bl_idname = "wm.icosa_get_device_code"
    bl_label = "Icosa Gallery"
    bl_options = {'INTERNAL'}

    def execute(self, context):
        import webbrowser
        webbrowser.open(Config.ICOSA_GET_DEVICE_CODE)
        return {'FINISHED'}



class IcosaNewVersion(bpy.types.Operator):
    """Opens addon latest available release on github"""
    bl_idname = "wm.icosa_new_version"
    bl_label = "Icosa Gallery"
    bl_options = {'INTERNAL'}

    def execute(self, context):
        import webbrowser
        webbrowser.open('{}/releases/latest'.format(Config.GITHUB_REPOSITORY_URL))
        return {'FINISHED'}


class IcosaReportIssue(bpy.types.Operator):
    """Open an issue on github tracker"""
    bl_idname = "wm.icosa_report_issue"
    bl_label = "Icosa Gallery"
    bl_options = {'INTERNAL'}

    def execute(self, context):
        import webbrowser
        webbrowser.open(Config.ICOSA_REPORT_URL)
        return {'FINISHED'}


class IcosaHelp(bpy.types.Operator):
    """Opens the addon README on github"""
    bl_idname = "wm.icosa_help"
    bl_label = "Icosa Gallery"
    bl_options = {'INTERNAL'}

    def execute(self, context):
        import webbrowser
        webbrowser.open('{}/releases/latest'.format(Config.GITHUB_REPOSITORY_URL))
        return {'FINISHED'}


def activate_plugin():
    props = get_icosa_props()
    login = get_icosa_login_props()
    login.device_code = ''

    # Fill login/access_token
    cache_data = Cache.read()
    if 'username' in cache_data:
        login.email = cache_data['username']

    if 'access_token' in cache_data:
        props.icosa_api.access_token = cache_data['access_token']
        props.icosa_api.build_headers()
        props.icosa_api.request_user_info()
        props.icosa_api.use_mail = False
        props.icosa_api.use_device_code = True
    elif 'api_token' in cache_data:
        props.icosa_api.api_token = cache_data['api_token']
        props.icosa_api.build_headers()
        props.icosa_api.request_user_info()
        props.icosa_api.use_mail = False
        props.icosa_api.use_device_code = False

    global is_plugin_enabled
    is_plugin_enabled = True

    # TODO Implement a version check
    # try:
    #     requests_get(Config.ICOSA_PLUGIN_VERSION, hooks={'response': check_plugin_version})
    # except Exception as e:
    #     print('Error when checking for version: {}'.format(e))

    run_default_search()


class IcosaEnable(bpy.types.Operator):
    """Activate the addon (checks login, cache folders...)"""
    bl_idname = "wm.icosa_enable"
    bl_label = "Icosa Gallery"
    bl_options = {'INTERNAL'}

    enable: BoolProperty(default=True)
    def execute(self, context):
        if self.enable:
            activate_plugin()

        return {'FINISHED'}


class IcosaExportProps(bpy.types.PropertyGroup):
    filepath: StringProperty(
            name="Filepath",
            description="internal use",
            default="",
            )
    selection: BoolProperty(
            name="Selection only",
            description="Determines which meshes are exported",
            default=False,
            )


class _IcosaState:
    """Singleton to store state"""
    __slots__ = (
        "uploading",
        "size_label",
        "model_url",
        "publish_url",
        "report_message",
        "report_type",
        )

    def __init__(self):
        self.uploading = False
        self.size_label = ""
        self.model_url = ""
        self.publish_url = ""
        self.report_message = ""
        self.report_type = ''

sf_state = _IcosaState()
del _IcosaState

# remove file copy
def terminate(filepath):
    tempdir = os.path.dirname(filepath)
    if os.path.exists(tempdir):
        shutil.rmtree(tempdir)

def upload_report(report_message, report_type):
    sf_state.report_message = report_message
    sf_state.report_type = report_type


def upload_as_multipart(filepath, filename):
    """Upload file using multipart form encoding instead of JSON"""
    props = get_icosa_props()
    api = props.icosa_api

    # Create form data
    form = {
        "files": (filename, open(filepath, 'rb'), 'application/zip')
    }

    _headers = api.headers.copy()
    # Don't set Content-Type as requests will set it automatically with the boundary

    modelUid = ""
    requestFunction = requests.post
    uploadUrl = Config.ICOSA_UPLOAD

    # Upload and parse the result
    try:

        r = requestFunction(
            uploadUrl,
            files=form,
            headers=_headers
        )
    except requests.exceptions.RequestException as e:
        return upload_report("Upload failed. Error: %s" % str(e), 'WARNING')

    if r.status_code not in [requests.codes.ok, requests.codes.created, requests.codes.no_content]:
        return upload_report("Upload failed. Error code: %s\nMessage:\n%s" % (str(r.status_code), str(r)), 'WARNING')
    else:
        try:
            result = r.json()
            sf_state.model_url = Config.ICOSA_URL + "/view/" + result["assetId"]
            sf_state.publish_url = result['publishUrl']
        except:
            sf_state.model_url = Config.ICOSA_URL + "/view/" + modelUid
            sf_state.publish_url = ""

        # Open uploads page in browser
        import webbrowser
        webbrowser.open(Config.ICOSA_URL + "/uploads")

        return upload_report("Upload complete. Available on your icosa.gallery dashboard.", 'INFO')


class ExportIcosa(bpy.types.Operator):
    """Upload your model to Icosa Gallery"""
    bl_idname = "wm.icosa_export"
    bl_label = "Upload"

    _timer = None
    _thread = None

    def modal(self, context, event):
        if event.type == 'TIMER':
            if not self._thread.is_alive():
                wm = context.window_manager
                props = wm.icosa_export

                terminate(props.filepath)

                if context.area:
                    context.area.tag_redraw()

                # forward message from upload thread
                if not sf_state.report_type:
                    sf_state.report_type = 'ERROR'
                self.report({sf_state.report_type}, sf_state.report_message)

                wm.event_timer_remove(self._timer)
                self._thread.join()
                sf_state.uploading = False
                return {'FINISHED'}

        return {'PASS_THROUGH'}

    def execute(self, context):

        if sf_state.uploading:
            self.report({'WARNING'}, "Please wait till current upload is finished")
            return {'CANCELLED'}

        wm = context.window_manager
        props = wm.icosa_export
        sf_state.model_url = ""

        # Prepare to save the file
        binary_path = bpy.app.binary_path
        script_path = os.path.dirname(os.path.realpath(__file__))
        basename, ext = os.path.splitext(bpy.data.filepath)
        if not basename:
            basename = os.path.join(basename, "temp")
        if not ext:
            ext = ".blend"
        tempdir = tempfile.mkdtemp()
        filepath = os.path.join(tempdir, "export-icosa" + ext)

        ICOSA_EXPORT_DATA_FILE = os.path.join(tempdir, "export-icosa.json")

        try:
            # save a copy of actual scene but don't interfere with the users models
            bpy.ops.wm.save_as_mainfile(filepath=filepath, compress=True, copy=True)

            with open(ICOSA_EXPORT_DATA_FILE, 'w') as s:
                json.dump({
                        "selection": props.selection,
                        }, s)

            subprocess.check_call([
                    binary_path,
                    "--background",
                    "-noaudio",
                    filepath,
                    "--python", os.path.join(script_path, "pack_for_export.py"),
                    "--", tempdir
                    ])

            os.remove(filepath)

            # read subprocess call results
            with open(ICOSA_EXPORT_DATA_FILE, 'r') as s:
                r = json.load(s)
                size = r["size"]
                props.filepath = r["filepath"]
                filename = r["filename"]

            os.remove(ICOSA_EXPORT_DATA_FILE)

        except Exception as e:
            self.report({'WARNING'}, "Error occured while preparing your file: %s" % str(e))
            return {'FINISHED'}

        # Check the generated file size against the user plans, to know if the upload will succeed
        upload_limit = Config.ICOSA_UPLOAD_LIMITS['basic']
        if size > upload_limit:
            human_size_limit    = Utils.humanify_size(upload_limit)
            human_exported_size = Utils.humanify_size(size)
            self.report({'ERROR'}, "Upload size is above your plan upload limit: %s > %s" % (human_exported_size, human_size_limit))
            return {'FINISHED'}

        sf_state.uploading = True
        sf_state.size_label = Utils.humanify_size(size)
        self._thread = threading.Thread(
                target=upload_as_multipart,
                args=(props.filepath, filename),
                )
        self._thread.start()

        wm.modal_handler_add(self)
        self._timer = wm.event_timer_add(1.0, window=context.window)
        
        return {'RUNNING_MODAL'}

    def cancel(self, context):
        wm = context.window_manager
        wm.event_timer_remove(self._timer)
        self._thread.join()

def get_temporary_path():

    # Try preferences cache directory first (if available)
    prefs = _get_addon_preferences()
    cachePath = None
    if prefs is not None:
        try:
            cachePath = getattr(prefs, 'cachePath', None)
        except Exception:
            cachePath = None

    if cachePath:
        return cachePath

    # Rely on Blender temporary directory
    try:
        if bpy.app.version == (2, 79, 0):
            td = getattr(bpy.context.user_preferences.filepaths, 'temporary_directory', '')
            return td or tempfile.mkdtemp()
        else:
            td = getattr(bpy.context.preferences.filepaths, 'temporary_directory', '')
            return td or (getattr(bpy.app, 'tempdir', None) or tempfile.mkdtemp())
    except Exception:
        # As a last resort
        return tempfile.mkdtemp()

def updateCacheDirectory(self, context):

    # Get the cache path from the preferences, or a default temporary
    path = os.path.abspath(get_temporary_path())

    # Delete the old directory
    # Won't delete anything upon plugin intialization, only when switching path in preferences
    if Config.ICOSA_TEMP_DIR and os.path.exists(Config.ICOSA_TEMP_DIR) and os.path.isdir(Config.ICOSA_TEMP_DIR):
        shutil.rmtree(Config.ICOSA_TEMP_DIR)

    # Create the paths and directories for temporary directories
    Config.ICOSA_TEMP_DIR = os.path.join(path, "icosa_downloads")
    Config.ICOSA_THUMB_DIR = os.path.join(Config.ICOSA_TEMP_DIR, 'thumbnails')
    Config.ICOSA_MODEL_DIR = os.path.join(Config.ICOSA_TEMP_DIR, 'imports')
    if not os.path.exists(Config.ICOSA_TEMP_DIR): os.makedirs(Config.ICOSA_TEMP_DIR)
    if not os.path.exists(Config.ICOSA_THUMB_DIR): os.makedirs(Config.ICOSA_THUMB_DIR)
    if not os.path.exists(Config.ICOSA_MODEL_DIR): os.makedirs(Config.ICOSA_MODEL_DIR)

class IcosaAddonPreferences(bpy.types.AddonPreferences):
    bl_idname = _addon_key()
    cachePath: StringProperty(
        name="Cache folder",
        description=(
            "Temporary directory for downloads from icosa.gallery\n"
            "Set by the OS by default, make sure to have write access\n"
            "to this directory if you set it manually"
        ),
        subtype='DIR_PATH',
        update=updateCacheDirectory
    )
    downloadHistory: StringProperty(
        name="Download history file",
        description=(
            ".csv file containing your downloads from icosa.gallery\n"
            "If valid, the name, license and url of every model you\n"
            "download through the plugin will be saved in this file"
        ),
        subtype='FILE_PATH'
    )
    materialLibraryPath: StringProperty(
        name="Material library file",
        description=(
            ".blend file containing material library for imported models\n"
            "When set, materials from imported GLTF files will be swapped\n"
            "with matching materials from this library by name"
        ),
        subtype='FILE_PATH'
    )
    materialSuffixPattern: StringProperty(
        name="Material suffix to remove",
        description=(
            "Pattern to remove from material names when matching\n"
            "Example: '.001' to match 'Material.001' with 'Material'"
        ),
        default=""
    )
    def draw(self, context):
        layout = self.layout
        layout.prop(self, "cachePath", text="Download directory")
        layout.prop(self, "downloadHistory", text="Download history (.csv)")
        layout.separator()
        layout.label(text="Material Swapping:")

        # Show status of material library
        library_path = get_material_library_path()
        if library_path:
            addon_dir = os.path.dirname(os.path.realpath(__file__))
            default_library = os.path.join(addon_dir, "openbrush-materials.blend")

            if library_path == default_library:
                box = layout.box()
                box.label(text="Using bundled Open Brush materials", icon='CHECKMARK')
            else:
                box = layout.box()
                box.label(text="Using custom material library", icon='CHECKMARK')
        else:
            box = layout.box()
            box.label(text="No material library found", icon='ERROR')

        layout.prop(self, "materialLibraryPath", text="Custom library (.blend)")
        layout.prop(self, "materialSuffixPattern", text="Suffix to remove")

classes = (
    IcosaAddonPreferences,

    # Properties
    IcosaBrowserProps,
    IcosaLoginProps,
    IcosaBrowserPropsProxy,
    IcosaExportProps,

    # Panels
    LoginPanel,
    IcosaBrowse,
    IcosaExportPanel,
    IcosaPanel,

    # Operators
    IcosaEnable,
    IcosaCreateAccount,
    IcosaGetDeviceCode,
    LoginModal,
    IcosaNewVersion,
    IcosaHelp,
    IcosaReportIssue,
    IcosaSearch,
    IcosaSearchPreviousResults,
    IcosaSearchNextResults,
    IcosaBrowseCollection,
    IcosaBackToCollections,
    IcosaCreateCollection,
    IcosaAddAssetToCollection,
    IcosaCreateCollectionWithAsset,
    ImportModalOperator,
    ViewOnIcosaGallery,
    IcosaDownloadModel,
    IcosaImportTilt,
    IcosaLogger,
    ExportIcosa,
    )

# TODO
# def check_plugin_version(request, *args, **kwargs):
#     response = request.json()
#     icosa_props = get_icosa_props()
#     if response and len(response):
#         latest_release_version = response[0]['tag_name'].replace('.', '')
#         current_version = str(bl_info['version']).replace(',', '').replace('(', '').replace(')', '').replace(' ', '')
#
#         if latest_release_version == current_version:
#             print('You are using the latest version({})'.format(response[0]['tag_name']))
#             icosa_props.is_latest_version = 1
#         else:
#             print('A new version is available: {}'.format(response[0]['tag_name']))
#             icosa_props.is_latest_version = 0
#     else:
#         print('Failed to retrieve plugin version')
#         icosa_props.is_latest_version = -2

def register():
    icosa_icon = bpy.utils.previews.new()
    icons_dir      = os.path.dirname(__file__)
    icosa_icon.load("icosa_icon", os.path.join(icons_dir, "logo.png"), 'IMAGE')
    icosa_icon.load("0",    os.path.join(icons_dir, "placeholder.png"), 'IMAGE')

    res = []
    res.append(('NORESULTS', 'empty', "", icosa_icon['0'].icon_id, 0))
    preview_collection['default'] = tuple(res)
    preview_collection['icosa_icon'] = icosa_icon
    bpy.types.WindowManager.result_previews = EnumProperty(items=list_current_results)

    for cls in classes:
        bpy.utils.register_class(cls)

    bpy.types.WindowManager.icosa_browser = PointerProperty(type=IcosaBrowserProps)
    bpy.types.WindowManager.icosa_browser_proxy = PointerProperty(type=IcosaBrowserPropsProxy)
    bpy.types.WindowManager.icosa_api = PointerProperty(type=IcosaLoginProps)
    bpy.types.WindowManager.icosa_export = PointerProperty(type=IcosaExportProps)

    # If a cache path was set in preferences, use it
    updateCacheDirectory(None, context=bpy.context)

def unregister():
    for cls in classes:
        bpy.utils.unregister_class(cls)

    del bpy.types.WindowManager.icosa_api
    del bpy.types.WindowManager.icosa_browser
    del bpy.types.WindowManager.icosa_browser_proxy
    del bpy.types.WindowManager.icosa_export

    bpy.utils.previews.remove(preview_collection['icosa_icon'])
    del bpy.types.WindowManager.result_previews
    Utils.clean_thumbnail_directory()


if __name__ == "__main__":
    register()
