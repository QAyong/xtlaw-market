"""Propose stable GitHub skill releases without executing their contents."""
import base64
import hashlib
from xml.etree import ElementTree
import io
import json
import os
from pathlib import Path
import re
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
LIMIT = 8 * 1024 * 1024


def require(condition, message):
    if not condition:
        raise ValueError(message)


def version(value):
    require(re.fullmatch(r'(0|[1-9]\d{0,8})(\.(0|[1-9]\d{0,8})){2}', value, re.ASCII), 'Expected x.y.z')
    return tuple(map(int, value.split('.')))


def download(url):
    request = Request(url)
    token = os.environ.get('GH_TOKEN')
    if token and url.startswith('https://api.github.com/repos/'):
        # Never forward the workflow token to redirects or asset hosts.
        request.add_unredirected_header('Authorization', f'Bearer {token}')
    with urlopen(request, timeout=30) as response:
        data = response.read(LIMIT + 1)
        require(len(data) <= LIMIT, 'External skill exceeds 8 MiB')
        return data


def inspect_skill(data, identity, release):
    with ZipFile(io.BytesIO(data)) as archive:
        paths = archive.namelist()
        require(len(paths) == len(set(paths)) <= 512, 'Duplicate or excessive ZIP entries')
        require(sum(item.file_size for item in archive.infolist()) <= LIMIT, 'Expanded skill exceeds 8 MiB')
        for item in archive.infolist():
            require((item.external_attr >> 16 & 0o170000) != 0o120000, 'Symlink in skill')
            require(re.fullmatch(r'[A-Za-z0-9_.\-/]+', item.filename) and
                    not set(item.filename.split('/')) & {'', '.', '..'}, 'Unsafe file name')
        require(archive.testzip() is None, 'Corrupt ZIP')
        manifest = json.loads(archive.read('extension.json'))
        require(manifest['id'] == identity and manifest['version'] == release, 'Identity or version mismatch')
        require(manifest['format'] == 'compiled' and manifest['apiVersion'] == 4 and
                manifest['schemaVersion'] == 1 and manifest.get('permissions', {}) == {} and
                set(manifest) <= {'format', 'id', 'version', 'apiVersion', 'schemaVersion', 'permissions',
                                  'engines', 'name', 'description', 'categories', 'tags', 'contributes', 'author', 'icon'},
                'Only pure API 4 skills are supported')
        require(set(manifest['contributes']) == {'skills'}, 'Unexpected contributions')
        skill, = manifest['contributes']['skills']
        require(skill['id'].startswith(identity + '.') and skill['path'] in paths and
                re.fullmatch(r'(?:skills/)?[a-z0-9-]+/SKILL\.md', skill['path']), 'Invalid skill')
        directory = skill['path'].removesuffix('SKILL.md')
        icon = manifest.get('icon')
        require(all(path in ('LICENSE', 'extension.json', icon) or path.startswith(directory)
                    for path in paths), 'Unexpected file outside skill')
        metadata = {'manifest': manifest}
        if 'icon' in manifest:
            require(icon == 'icon.svg' and icon in paths, 'Expected root icon.svg')
            svg = archive.read(icon)
            require(0 < len(svg) <= 65536 and b'<!' not in svg and b'<?' not in svg, 'Invalid SVG')
            root = ElementTree.fromstring(svg.decode('utf-8'))
            ns = '{http://www.w3.org/2000/svg}'
            require(root.tag == ns + 'svg', 'Expected SVG root')
            for node in root.iter():
                require(node.tag in {ns + tag for tag in ('svg', 'g', 'rect', 'circle', 'path', 'ellipse', 'polygon', 'line', 'polyline')}
                        and all(not key.lower().startswith('on') and key not in ('style', 'href')
                                and 'url(' not in value.lower() for key, value in node.attrib.items()),
                        'Expected a static SVG icon')
            metadata['iconUrl'] = 'data:image/svg+xml;base64,' + base64.b64encode(svg).decode('ascii')
        return metadata


def update(plugins, registration, fetch=download):
    repo, identity = registration['repository'], registration['id']
    require(re.fullmatch(r'[\w-]+/[\w-][\w.-]*', repo, re.ASCII), 'Invalid repository')
    repository = 'https://github.com/' + repo
    current = next((p for p in plugins if p['manifest']['id'] == identity), None)
    if current:
        require(current['repository'] == repository and current.get('source') == 'listed', 'ID conflict')
    try:
        latest = json.loads(fetch(f'https://api.github.com/repos/{repo}/releases/latest'))
    except HTTPError as error:
        if error.code != 404 or current:
            raise
        print(f'{repo}: waiting for first release')
        return False
    tag = latest['tag_name']
    require(tag.startswith('v') and not latest['draft'] and not latest['prerelease'], 'Expected stable vX.Y.Z')
    release = tag[1:]
    target = version(release)
    if current and target <= version(current['manifest']['version']):
        return False
    filename = f"{repo.split('/')[1]}-{release}.lexora-extension"
    asset, = [a for a in latest['assets'] if a['name'] == filename]
    url = f'{repository}/releases/download/{tag}/{filename}'
    require(asset['browser_download_url'] == url and 0 < asset['size'] <= LIMIT, 'Invalid asset')
    data = fetch(url)
    digest = hashlib.sha256(data).hexdigest()
    require(len(data) == asset['size'] and asset.get('digest') == 'sha256:' + digest, 'Asset integrity mismatch')
    entry = {'kind': 'skill', 'source': 'listed', **inspect_skill(data, identity, release),
             'repository': repository, 'artifact': {'url': url, 'sha256': digest, 'size': len(data)}}
    if current:
        plugins[plugins.index(current)] = entry
    else:
        plugins.append(entry)
    print(f'{repo} {tag} {digest}')
    return True


def main():
    index = ROOT / 'catalog/v1/index.json'
    catalog = json.loads(index.read_bytes())
    seen = set()
    changed = False
    for path in sorted((ROOT / 'external').glob('*.json')):
        registration = json.loads(path.read_bytes())
        require(registration['id'] not in seen, 'Duplicate external ID')
        seen.add(registration['id'])
        changed |= update(catalog['plugins'], registration)
    if changed:
        index.write_text(json.dumps(catalog, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


if __name__ == '__main__':
    main()
