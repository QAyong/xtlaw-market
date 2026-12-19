import hashlib
import io
import json
import unittest
from urllib.error import HTTPError
from zipfile import ZipFile

from external import update

REG = {'id': 'tests.coach', 'repository': 'example/coach'}


def release(version='1.0.0', corrupt=False, svg=None, **changes):
    package = io.BytesIO()
    manifest = {'id': REG['id'], 'version': version, 'schemaVersion': 1, 'apiVersion': 4,
                'format': 'compiled', 'name': 'Coach', 'engines': {'lexora': '>=0.7.2 <1.0.0'},
                'contributes': {'skills': [{'id': 'tests.coach.main', 'path': 'coach/SKILL.md'}]}}
    manifest.update(changes)
    with ZipFile(package, 'w') as archive:
        if svg is not None:
            manifest['icon'] = 'icon.svg'
            archive.writestr('icon.svg', svg)
        archive.writestr('extension.json', json.dumps(manifest))
        archive.writestr('coach/SKILL.md', '---\nname: coach\ndescription: Test\n---\nCoach')
    data = package.getvalue()
    name = f'coach-{version}.lexora-extension'
    url = f'https://github.com/example/coach/releases/download/v{version}/{name}'
    asset = {'name': name, 'browser_download_url': url, 'size': len(data),
             'digest': 'sha256:' + hashlib.sha256(data).hexdigest()}
    api = {'tag_name': 'v' + version, 'draft': False, 'prerelease': False, 'assets': [asset]}
    return {'https://api.github.com/repos/example/coach/releases/latest': json.dumps(api),
            url: data[::-1] if corrupt else data}.__getitem__


class ExternalTests(unittest.TestCase):
    def test_first_release_and_upgrade(self):
        plugins = []
        self.assertTrue(update(plugins, REG, release()))
        self.assertTrue(update(plugins, REG, release('1.10.0')))
        self.assertFalse(update(plugins, REG, release('1.2.0')))
        self.assertFalse(update(plugins, REG, release('1.10.0')))
        self.assertEqual(len(plugins), 1)
        self.assertEqual(plugins[0]['manifest']['version'], '1.10.0')

    def test_reject_unexpected_assets(self):
        plugins = []
        for fetch in (release(corrupt=True), release(id='tests.other'), release(entry='run.js')):
            with self.assertRaises(ValueError):
                update(plugins, REG, fetch)
        self.assertEqual(plugins, [])

    def test_icon(self):
        plugins = []
        update(plugins, REG, release(svg='<svg xmlns="http://www.w3.org/2000/svg"><path/></svg>', author='QAyong'))
        self.assertTrue(plugins[0]['iconUrl'].startswith('data:image/svg+xml;base64,'))
        self.assertEqual(plugins[0]['manifest']['author'], 'QAyong')
        for fetch in (release(icon='icon.svg'), release(svg='x' * 65537),
                      release(svg='<svg xmlns="http://www.w3.org/2000/svg"><script/></svg>')):
            with self.assertRaises(ValueError):
                update([], REG, fetch)

    def test_unpublished(self):
        def missing(url):
            raise HTTPError(url, 404, 'Not Found', {}, None)
        self.assertFalse(update([], REG, missing))
