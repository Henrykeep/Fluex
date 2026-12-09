import asyncio
from types import SimpleNamespace

from backend.bilibili.ytdlp_bilibili import YtDlpBilibiliResolver, _extract_view_info


def test_season_reads_nested_video_durations():
    view = {'ugc_season': {'sections': [{'episodes': [
        {'bvid': 'BV15Hev6yEw1', 'title': '第一集', 'arc': {'duration': 557}},
        {'bvid': 'BV1BH8q6mECG', 'title': '第二集', 'page': {'duration': 602}},
    ]}]}}
    resolver = YtDlpBilibiliResolver(extractor=lambda _: {'id': 'BV15Hev6yEw1'}, view_extractor=lambda _: view)
    result = asyncio.run(resolver.resolve_series(SimpleNamespace(url='https://www.bilibili.com/video/BV15Hev6yEw1/')))
    assert [video.duration_seconds for video in result.videos] == [557, 602]


def test_flat_entries_with_titles_still_fetch_missing_durations():
    calls = []
    def view(bvid):
        calls.append(bvid)
        return {'pages': [{'page': 1, 'part': '课程', 'duration': 120}]}
    resolver = YtDlpBilibiliResolver(extractor=lambda _: {
        'id': 'BV15Hev6yEw1', 'title': '课程', 'entries': [{'id': 'BV15Hev6yEw1', 'title': '课程'}],
    }, view_extractor=view)
    result = asyncio.run(resolver.resolve_series(SimpleNamespace(url='https://www.bilibili.com/video/BV15Hev6yEw1/')))
    assert calls == ['BV15Hev6yEw1']
    assert result.videos[0].duration_seconds == 120


def test_season_expands_multi_page_episodes_and_normalizes_short_link_source_url():
    view = {
        'bvid': 'BV1ZiJC6KErq',
        'title': 'Blender MCP 动画',
        'pages': [
            {'page': 1, 'part': 'video_trimmed', 'duration': 577},
            {'page': 2, 'part': 'original_with_subs', 'duration': 583},
        ],
        'ugc_season': {
            'title': 'AI 创作',
            'sections': [{
                'episodes': [
                    {'bvid': 'BV1DkhF6aEaC', 'title': '第一集', 'arc': {'duration': 300}},
                    {
                        'bvid': 'BV1ZiJC6KErq',
                        'title': 'Blender MCP 动画',
                        'arc': {'duration': 1160},
                        'page': {'page': 1, 'part': 'video_trimmed', 'duration': 577},
                        'pages': [
                            {'page': 1, 'part': 'video_trimmed', 'duration': 577},
                            {'page': 2, 'part': 'original_with_subs', 'duration': 583},
                        ],
                    },
                ],
            }],
        },
    }
    resolver = YtDlpBilibiliResolver(
        extractor=lambda _: {'id': 'BV1ZiJC6KErq_p1', 'title': 'Blender MCP 动画'},
        view_extractor=lambda _: view,
    )
    result = asyncio.run(resolver.resolve_series(SimpleNamespace(url='https://b23.tv/fQ1qTYW')))
    assert result.source_url == 'https://www.bilibili.com/video/BV1ZiJC6KErq'
    assert [(v.video_id, v.item_index, v.title, v.duration_seconds, v.source_url) for v in result.videos] == [
        ('BV1DkhF6aEaC', 1, '第一集', 300, 'https://www.bilibili.com/video/BV1DkhF6aEaC'),
        ('BV1ZiJC6KErq', 1, 'Blender MCP 动画 - video_trimmed', 577, 'https://www.bilibili.com/video/BV1ZiJC6KErq'),
        ('BV1ZiJC6KErq_p2', 2, 'Blender MCP 动画 - original_with_subs', 583, 'https://www.bilibili.com/video/BV1ZiJC6KErq?p=2'),
    ]


def test_b23_part_link_expands_to_full_playlist_when_view_api_is_unavailable():
    calls = []

    def extractor(url):
        calls.append(url)
        if url == 'https://b23.tv/fQ1qTYW':
            return {
                'id': 'BV1ZiJC6KErq_p2',
                'title': 'Blender MCP 动画 p02 original_with_subs',
                'webpage_url': 'https://www.bilibili.com/video/BV1ZiJC6KErq?p=2&share_source=COPY',
                'duration': 583,
                'thumbnail': 'https://i0.hdslb.com/cover.jpg',
            }
        assert url == 'https://www.bilibili.com/video/BV1ZiJC6KErq'
        return {
            'id': 'BV1ZiJC6KErq',
            'title': 'Blender MCP 动画',
            'webpage_url': 'https://www.bilibili.com/video/BV1ZiJC6KErq',
            'entries': [
                {'url': 'https://www.bilibili.com/video/BV1ZiJC6KErq?p=1'},
                {'url': 'https://www.bilibili.com/video/BV1ZiJC6KErq?p=2'},
                {'url': 'https://www.bilibili.com/video/BV1ZiJC6KErq?p=3'},
            ],
        }

    def throttled(_bvid):
        raise RuntimeError('412')

    resolver = YtDlpBilibiliResolver(
        extractor=extractor, view_extractor=throttled, page_list_extractor=lambda _: [],
    )
    result = asyncio.run(resolver.resolve_series(SimpleNamespace(url='https://b23.tv/fQ1qTYW')))

    assert calls == ['https://b23.tv/fQ1qTYW', 'https://www.bilibili.com/video/BV1ZiJC6KErq']
    assert [(v.video_id, v.item_index, v.title) for v in result.videos] == [
        ('BV1ZiJC6KErq', 1, 'Blender MCP 动画 (P1)'),
        ('BV1ZiJC6KErq_p2', 2, 'Blender MCP 动画 (P2)'),
        ('BV1ZiJC6KErq_p3', 3, 'Blender MCP 动画 (P3)'),
    ]
    assert result.series_id == 'bilibili-BV1ZiJC6KErq_p2'
    assert result.title == 'Blender MCP 动画'
    assert result.source_url == 'https://www.bilibili.com/video/BV1ZiJC6KErq?p=2&share_source=COPY'
    assert [v.cover_url for v in result.videos] == ['https://i0.hdslb.com/cover.jpg'] * 3
    assert [v.duration_seconds for v in result.videos] == [0, 583, 0]


def test_part_link_series_identity_does_not_depend_on_view_api():
    part_payload = {
        'id': 'BV1ZiJC6KErq_p2',
        'title': 'Blender MCP 动画 p02 original_with_subs',
        'webpage_url': 'https://www.bilibili.com/video/BV1ZiJC6KErq?p=2&share_source=COPY',
    }
    root_payload = {
        'id': 'BV1ZiJC6KErq',
        'title': 'Blender MCP 动画',
        'webpage_url': 'https://www.bilibili.com/video/BV1ZiJC6KErq',
        'entries': [
            {'url': 'https://www.bilibili.com/video/BV1ZiJC6KErq?p=1'},
            {'url': 'https://www.bilibili.com/video/BV1ZiJC6KErq?p=2'},
        ],
    }
    view = {'bvid': 'BV1ZiJC6KErq', 'title': 'Blender MCP 动画', 'pages': [
        {'page': 1, 'part': 'video_trimmed', 'duration': 577},
        {'page': 2, 'part': 'original_with_subs', 'duration': 583},
    ]}

    def extractor(url):
        return part_payload if url == 'https://b23.tv/parity' else root_payload

    def throttled(_bvid):
        raise RuntimeError('412')

    healthy = asyncio.run(YtDlpBilibiliResolver(
        extractor=extractor, view_extractor=lambda _bvid: view, page_list_extractor=lambda _: [],
    ).resolve_series(SimpleNamespace(url='https://b23.tv/parity')))
    degraded = asyncio.run(YtDlpBilibiliResolver(
        extractor=extractor, view_extractor=throttled, page_list_extractor=lambda _: [],
    ).resolve_series(SimpleNamespace(url='https://b23.tv/parity')))

    assert (healthy.series_id, healthy.source_url) == (degraded.series_id, degraded.source_url)
    assert (degraded.series_id, degraded.source_url) == (
        'bilibili-BV1ZiJC6KErq_p2',
        'https://www.bilibili.com/video/BV1ZiJC6KErq?p=2&share_source=COPY',
    )


def test_part_one_without_page_query_still_expands_to_full_playlist():
    calls = []

    def extractor(url):
        calls.append(url)
        if url == 'https://b23.tv/one':
            return {'id': 'BV1ZiJC6KErq_p1', 'title': 'Blender MCP 动画 p01', 'webpage_url': 'https://www.bilibili.com/video/BV1ZiJC6KErq'}
        return {
            'id': 'BV1ZiJC6KErq',
            'title': 'Blender MCP 动画',
            'entries': [
                {'url': 'https://www.bilibili.com/video/BV1ZiJC6KErq?p=1'},
                {'url': 'https://www.bilibili.com/video/BV1ZiJC6KErq?p=2'},
            ],
        }

    def throttled(_bvid):
        raise RuntimeError('412')

    resolver = YtDlpBilibiliResolver(
        extractor=extractor, view_extractor=throttled, page_list_extractor=lambda _: [],
    )
    result = asyncio.run(resolver.resolve_series(SimpleNamespace(url='https://b23.tv/one')))

    assert calls == ['https://b23.tv/one', 'https://www.bilibili.com/video/BV1ZiJC6KErq']
    assert [v.item_index for v in result.videos] == [1, 2]


def test_failed_playlist_expansion_falls_back_to_single_video():
    def extractor(url):
        if url == 'https://b23.tv/broken':
            return {'id': 'BV1ZiJC6KErq_p2', 'title': 'Blender MCP 动画 p02', 'webpage_url': 'https://www.bilibili.com/video/BV1ZiJC6KErq?p=2'}
        raise RuntimeError('yt-dlp boom')

    def throttled(_bvid):
        raise RuntimeError('412')

    resolver = YtDlpBilibiliResolver(
        extractor=extractor, view_extractor=throttled, page_list_extractor=lambda _: [],
    )
    result = asyncio.run(resolver.resolve_series(SimpleNamespace(url='https://b23.tv/broken')))

    assert [(v.source_id, v.item_index) for v in result.videos] == [('BV1ZiJC6KErq', 2)]


def test_single_video_is_not_re_extracted_when_view_api_is_unavailable():
    calls = []

    def extractor(url):
        calls.append(url)
        return {'id': 'BV1xx411c7mD', 'title': 'Single', 'duration': 90, 'webpage_url': 'https://www.bilibili.com/video/BV1xx411c7mD'}

    def throttled(_bvid):
        raise RuntimeError('412')

    resolver = YtDlpBilibiliResolver(extractor=extractor, view_extractor=throttled)
    result = asyncio.run(resolver.resolve_series(SimpleNamespace(url='https://www.bilibili.com/video/BV1xx411c7mD')))

    assert calls == ['https://www.bilibili.com/video/BV1xx411c7mD']
    assert [v.source_id for v in result.videos] == ['BV1xx411c7mD']


def test_missing_durations_are_filled_from_page_list_when_view_api_is_unavailable():
    calls = []

    def extractor(url):
        if url == 'https://b23.tv/durations':
            return {'id': 'BV1ZiJC6KErq_p2', 'title': 'Blender MCP 动画 p02',
                    'webpage_url': 'https://www.bilibili.com/video/BV1ZiJC6KErq?p=2'}
        return {
            'id': 'BV1ZiJC6KErq',
            'title': 'Blender MCP 动画',
            'entries': [
                {'url': 'https://www.bilibili.com/video/BV1ZiJC6KErq?p=1'},
                {'url': 'https://www.bilibili.com/video/BV1ZiJC6KErq?p=2'},
                {'url': 'https://www.bilibili.com/video/BV1ZiJC6KErq?p=3'},
            ],
        }

    def throttled(_bvid):
        raise RuntimeError('412')

    def pages(bvid):
        calls.append(bvid)
        return [
            {'page': 1, 'duration': 577},
            {'page': 2, 'duration': 583},
            {'page': 3, 'duration': 590},
        ]

    resolver = YtDlpBilibiliResolver(
        extractor=extractor, view_extractor=throttled, page_list_extractor=pages,
    )
    result = asyncio.run(resolver.resolve_series(SimpleNamespace(url='https://b23.tv/durations')))

    assert calls == ['BV1ZiJC6KErq']
    assert [v.duration_seconds for v in result.videos] == [577, 583, 590]


def test_page_list_failure_is_tolerated():
    def extractor(url):
        if url == 'https://b23.tv/durations-broken':
            return {'id': 'BV1ZiJC6KErq_p2', 'title': 'Blender MCP 动画 p02', 'duration': 583,
                    'webpage_url': 'https://www.bilibili.com/video/BV1ZiJC6KErq?p=2'}
        return {
            'id': 'BV1ZiJC6KErq',
            'title': 'Blender MCP 动画',
            'entries': [
                {'url': 'https://www.bilibili.com/video/BV1ZiJC6KErq?p=1'},
                {'url': 'https://www.bilibili.com/video/BV1ZiJC6KErq?p=2'},
                {'url': 'https://www.bilibili.com/video/BV1ZiJC6KErq?p=3'},
            ],
        }

    def throttled(_bvid):
        raise RuntimeError('412')

    def broken_pages(_bvid):
        raise RuntimeError('pagelist boom')

    resolver = YtDlpBilibiliResolver(
        extractor=extractor, view_extractor=throttled, page_list_extractor=broken_pages,
    )
    result = asyncio.run(resolver.resolve_series(SimpleNamespace(url='https://b23.tv/durations-broken')))

    assert [(v.item_index, v.duration_seconds) for v in result.videos] == [(1, 0), (2, 583), (3, 0)]


def test_page_list_fills_durations_per_bvid_in_multi_episode_series():
    calls = []

    def extractor(_url):
        return {
            'id': 'BV1ZiJC6KErq',
            'title': 'AI 创作合集',
            'entries': [
                {'id': 'BV1DkhF6aEaC', 'title': '第一集'},
                {'id': 'BV1BH8q6mECG', 'title': '第二集'},
            ],
        }

    def throttled(_bvid):
        raise RuntimeError('412')

    def pages(bvid):
        calls.append(bvid)
        return {
            'BV1DkhF6aEaC': [{'page': 1, 'duration': 300}],
            'BV1BH8q6mECG': [{'page': 1, 'duration': 602}],
        }[bvid]

    resolver = YtDlpBilibiliResolver(
        extractor=extractor, view_extractor=throttled, page_list_extractor=pages,
    )
    result = asyncio.run(resolver.resolve_series(SimpleNamespace(url='https://b23.tv/season')))

    assert calls == ['BV1DkhF6aEaC', 'BV1BH8q6mECG']
    assert [v.duration_seconds for v in result.videos] == [300, 602]


def test_page_list_enrichment_is_capped_per_import():
    calls = []
    ids = [f'BV1xx411c7m{i}' for i in range(10)]

    def extractor(_url):
        return {
            'id': ids[0],
            'title': 'Series',
            'entries': [{'id': bvid, 'title': bvid} for bvid in ids],
        }

    def throttled(_bvid):
        raise RuntimeError('412')

    def pages(bvid):
        calls.append(bvid)
        return [{'page': 1, 'duration': 100}]

    resolver = YtDlpBilibiliResolver(
        extractor=extractor, view_extractor=throttled, page_list_extractor=pages,
    )
    result = asyncio.run(resolver.resolve_series(SimpleNamespace(url='https://b23.tv/many')))

    assert calls == ids[:8]
    assert [v.duration_seconds for v in result.videos] == [100] * 8 + [0, 0]


def test_page_list_is_not_requested_when_durations_are_known():
    calls = []

    def extractor(_url):
        return {'id': 'BV1xx411c7mD', 'title': 'Single', 'duration': 90,
                'webpage_url': 'https://www.bilibili.com/video/BV1xx411c7mD'}

    def throttled(_bvid):
        raise RuntimeError('412')

    def pages(bvid):
        calls.append(bvid)
        return []

    resolver = YtDlpBilibiliResolver(
        extractor=extractor, view_extractor=throttled, page_list_extractor=pages,
    )
    result = asyncio.run(resolver.resolve_series(SimpleNamespace(url='https://www.bilibili.com/video/BV1xx411c7mD')))

    assert calls == []
    assert [v.duration_seconds for v in result.videos] == [90]


def test_view_api_bypasses_environment_proxies(monkeypatch):
    seen = {}

    class Response:
        def raise_for_status(self):
            pass

        def json(self):
            return {'code': 0, 'data': {'title': 'Video'}}

    def get(_url, **kwargs):
        seen.update(kwargs)
        return Response()

    monkeypatch.setattr('backend.bilibili.ytdlp_bilibili.httpx.get', get)
    assert _extract_view_info('BV1xx411c7mD')['title'] == 'Video'
    assert seen['trust_env'] is False
