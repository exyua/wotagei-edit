"""Read Sony NonRealTimeMeta in local camera files. Python 3.10+.

Read only. No folder search, video decode, LUT, network, or PR changes.
Handles a bounded subset of ISO BMFF meta/xml boxes and matching XMLs.
Use: python scripts/sourcecolor.py A.MP4 B.MP4 --xml B.XML A.XML
Input IDs follow argument order. Matching uses material IDs, never list order.
A matching recording record cannot prove that current pixels are ungraded.
"""
import argparse
from collections import defaultdict
import json
from pathlib import Path
import re
import sys
import xml.etree.ElementTree as ET

LIMIT = 1024 * 1024
CAPTURE = {'CaptureGammaEquation':'gamma', 'CaptureColorPrimaries':'gamut',
           'CodingEquations':'matrix'}
FIELDS = ('gamma', 'gamut', 'matrix', 'capture_fps', 'format_fps', 'duration_frames')
UNSET = frozenset(('', '0', 'unknown', 'unspecified', 'undefined', 'unset', 'unavailable',
                   'notset', 'notspecified', 'norecord', 'notrecorded', 'na', 'null', 'none'))


class ReadIssue(Exception):
    """Machine-readable issue without private paths or file content."""


class Target(ET.TreeBuilder):
    def doctype(self, *args):
        raise ReadIssue('unsupported_xml')


def tag(node):
    return node.tag.rsplit('}',1)[-1]


def read_record(data):
    """Allowlist only the camera fields used in editorial checks."""
    if not 0 < len(data) <= LIMIT:
        raise ReadIssue('xml_size')
    root = ET.fromstring(data, parser=ET.XMLParser(target=Target()))
    if tag(root) != 'NonRealTimeMeta':
        raise ReadIssue('not_camera_xml')
    fields = {}

    def put(key, value):
        if value is None or not value.strip():
            return
        val = value.strip().lower()
        if key == 'material':
            if not re.fullmatch('[a-f0-9]{64}',val) or set(val)=={'0'}:
                raise ReadIssue('invalid_material_id')
        elif key == 'duration_frames':
            if not re.fullmatch('[0-9]{1,12}',val) or int(val)<1:
                raise ReadIssue('invalid_duration')
            val = int(val)
        elif not re.fullmatch(r'[a-z0-9 ._()/+-]{1,48}',val):
            raise ReadIssue('unrecognized_field')
        elif key in ('capture_fps','format_fps'):
            # Normalize 25.00p to 25p without rounding 23.98 to a timeline rate.
            m=re.fullmatch(r'([0-9]{1,5})(?:[.]([0-9]{1,8}))?([pi]?)',val)
            if m:
                decimal=(m[2] or '').rstrip('0')
                val=str(int(m[1]))+('.'+decimal if decimal else '')+m[3]
        if key in fields and fields[key] != val:
            raise ReadIssue('multiple_field_values')
        fields[key] = val

    for child in root:
        kind=tag(child)
        if kind == 'TargetMaterial':
            put('material',child.get('umidRef'))
        elif kind == 'Duration':
            put('duration_frames',child.get('value'))
        elif kind == 'VideoFormat':
            for row in child:
                if tag(row) == 'VideoFrame':
                    put('capture_fps',row.get('captureFps'))
                    put('format_fps',row.get('formatFps'))
        elif kind == 'AcquisitionRecord':
            for group in child:
                if tag(group) != 'Group' or group.get('name')!='CameraUnitMetadataSet':
                    continue
                for item in group:
                    key=CAPTURE.get(item.get('name'))
                    if tag(item) == 'Item' and key:
                        put(key,item.get('value'))
    return fields


def movie_record(stream, length):
    """Read box headers and short XML payloads only, skipping all sample data."""
    count=0
    budget=2*LIMIT
    records=[]
    def get(at,size):
        stream.seek(at)
        block=stream.read(size)
        if len(block)!=size:
            raise ReadIssue('truncated_box')
        return block
    def scan(lo,hi,parent,depth):
        nonlocal count,budget
        if depth>4:
            raise ReadIssue('box_depth')
        while lo<hi:
            count+=1
            if count>16384 or hi-lo<8:
                raise ReadIssue('box_layout')
            header=get(lo,8)
            size=int.from_bytes(header[:4],'big')
            key=header[4:]
            base=lo+8
            if size==1:
                if hi-base<8:
                    raise ReadIssue('truncated_box')
                size=int.from_bytes(get(base,8),'big')
                base+=8
            elif size==0:
                size=hi-lo
            end=lo+size
            if not base<=end<=hi:
                raise ReadIssue('invalid_box_size')
            if key==b'moov' and parent is None:
                scan(base,end,key,depth+1)
            elif key==b'udta' and parent==b'moov':
                scan(base,end,key,depth+1)
            elif key==b'meta' and parent in (None,b'moov',b'udta'):
                # Only handle version-0 FullBox layout. Other tag layouts
                # (for example some QuickTime variants) are left to the NLE.
                if end-base>=4 and get(base,4)==bytes(4):
                    scan(base+4,end,key,depth+1)
            elif key==b'xml ' and parent==b'meta':
                if end-base<5 or get(base,4)!=bytes(4):
                    raise ReadIssue('unsupported_xml_box')
                n=end-base-4
                budget-=n
                if n>LIMIT or budget<0:
                    raise ReadIssue('xml_size')
                raw=get(base+4,n).rstrip(b'\x00')
                try:
                    records.append(read_record(raw))
                except ReadIssue as exc:
                    if str(exc)!='not_camera_xml':
                        raise
            lo=end
    scan(0,length,None,0)
    if not records:
        raise ReadIssue('no_supported_record')
    if len(records)>1:
        raise ReadIssue('multiple_camera_records')
    return records[0]


def load_file(path, is_xml):
    try:
        if (str(path).startswith(('//','\\\\')) or path.is_symlink()
            or path.suffix.lower() not in (('.xml',) if is_xml else ('.mp4','.mov','.m4v'))):
            raise ReadIssue('local_file_only')
        exact=path.resolve(strict=True)
        if str(exact).startswith(('//','\\\\')) or not exact.is_file():
            raise ReadIssue('local_file_only')
        before=exact.stat()
        with exact.open('rb') as stream:
            if is_xml:
                record=read_record(stream.read(LIMIT+1))
            else:
                record=movie_record(stream,before.st_size)
        after=exact.stat()
        if (before.st_size,before.st_mtime_ns)!=(after.st_size,after.st_mtime_ns):
            raise ReadIssue('file_changed')
        return record
    except (OSError,RuntimeError,ValueError):
        raise ReadIssue('read_error') from None


def inspect(videos, xmls=(), names=False):
    if not videos or len(videos)+len(xmls)>512:
        raise ValueError('请指定视频，每批视频和 XML 合计最多 512 个')
    medias=[]
    records={}
    video_ids=defaultdict(list)
    xml_ids=defaultdict(list)
    for is_xml, group in [(False,videos),(True,xmls)]:
        for num,path in enumerate(group,1):
            label=('X' if is_xml else 'M')+str(num)
            output={'id':label}
            if names:
                output['name']=path.name
            medias.append(output)
            try:
                entry=load_file(path,is_xml)
            except ReadIssue as ex:
                output['review']=[str(ex)]
                continue
            except (ET.ParseError,LookupError,UnicodeError,OverflowError,RecursionError):
                output['review']=['xml_parse']
                continue
            output['record']={k:entry[k] for k in FIELDS if k in entry}
            output['review']=[]
            if not {'gamma','gamut'}.issubset(entry):
                output['review'].append('missing_color_fields')
            unknown=[k for k in ('gamma','gamut','matrix','capture_fps','format_fps')
                     if k in entry and re.sub('[^a-z0-9]','',entry[k]) in UNSET]
            if unknown:
                output['review'].append('unspecified_fields')
                output['unknown_fields']=unknown
            if entry.get('capture_fps') and entry.get('format_fps') and entry['capture_fps']!=entry['format_fps']:
                output['review'].append('frame_rate_fields_differ')
            if not entry.get('material'):
                output['review'].append('no_material_id')
                continue
            records[label]=entry
            (xml_ids if is_xml else video_ids)[entry['material']].append(label)
    for output in medias:
        label=output['id']
        if label not in records:
            continue
        material=records[label]['material']
        movies,sides=video_ids[material],xml_ids[material]
        is_xml=label.startswith('X')
        issues=output['review']
        output['matching_ids']=(movies if is_xml else sides).copy()
        if len(movies)>1:
            issues.append('same_id_multiple_movies')
        if len(sides)>1:
            issues.append('same_id_multiple_xmls')
        if is_xml and not movies:
            issues.append('no_matching_movie')
        if not is_xml and xmls and not sides:
            issues.append('no_matching_xml')
        peers=movies+sides
        diff=[k for k in FIELDS if len({records[i][k] for i in peers if k in records[i]})>1]
        if diff:
            issues.append('metadata_conflict')
            output['conflicts']=diff
        if len(peers)>1 and any(len({k in records[i] for i in peers})>1 for k in FIELDS):
            issues.append('unequal_fields')
    return dict(scope='recording_metadata_only',current_pixels='not_checked',
                note='只核拍摄记录。代理可能沿用原片记录，review 为空也不能据此套 LUT。'
                     'M 和 X 按视频和 XML 的输入顺序编号，matching_ids 仅表示素材标识相同。'
                     '未配对不根据同名补填。gamma、gamut、matrix 分别是拍摄曲线、原色和编码矩阵。'
                     '需另查原片、量化范围、工程解释与中间片。',files=medias)


def main():
    p=argparse.ArgumentParser(description=__doc__,formatter_class=argparse.RawDescriptionHelpFormatter,
                              allow_abbrev=False)
    p.add_argument('videos',nargs='+',type=Path,help='本地 MP4 或 MOV，先列视频再列 XML')
    p.add_argument('--xml',action='extend',nargs='+',default=[],type=Path,help='可选，显式给出要比对的 Sony XML')
    p.add_argument('--names',action='store_true',help='附加文件名，默认只显示编号')
    args=p.parse_args()
    try:
        data=inspect(args.videos,args.xml,args.names)
        escape=(sys.stdout.encoding or '').lower() not in ('utf-8','utf8','utf-8-sig')
        print(json.dumps(data,ensure_ascii=escape,indent=2))
    except (OSError,ValueError) as exc:
        p.error(str(exc))


if __name__=='__main__':
    main()
