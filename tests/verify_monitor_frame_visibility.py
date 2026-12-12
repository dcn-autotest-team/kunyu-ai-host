"""No remote stage: exercise offscreen monitor with decoded local JPEG frames."""
import io
import json
import os
import time
import unittest
from urllib.parse import urlsplit

from PIL import Image
from tests import verify_monitor_mobile as existing


class MonitorVisibility(unittest.TestCase):
    setUpClass = classmethod(existing.Monitor.setUpClass.__func__)
    tearDownClass = classmethod(existing.Monitor.tearDownClass.__func__)
    refresh = existing.Monitor.refresh

    def stub(self, route):
        if urlsplit(route.request.url).path.endswith('/api/show/frame'):
            self.frame_requests += 1
            return route.fulfill(content_type='image/jpeg', body=self.jpeg, headers={
                'X-Frame-Ts':str(self.frame_requests), 'X-Frame-Width':'1280', 'X-Frame-Height':'720'})
        return existing.Monitor.stub(self,route)

    def setUp(self):
        self.frame_requests = 0
        buf = io.BytesIO()
        Image.new('RGB',(1280,720), '#a51127').save(buf,'JPEG')
        self.jpeg = buf.getvalue()
        existing.Monitor.setUp(self)
        self.page.set_viewport_size({'width':390,'height':650})
        self.page.locator('#program').scroll_into_view_if_needed()
        self.page.wait_for_function("() => document.querySelector('#program .prog-live')?.naturalWidth===1280")

    def test_offscreen_skips_jpeg_and_restores_monitor_on_return(self):
        p = self.page
        p.evaluate('window.scrollTo(0, document.documentElement.scrollHeight)')
        p.wait_for_function("() => (document.querySelector('#program').getBoundingClientRect().bottom<0)")
        p.wait_for_timeout(400)
        count = self.frame_requests
        p.wait_for_timeout(1050)
        self.assertEqual(self.frame_requests,count,'offscreen monitor downloaded JPEGs')
        p.locator('#program').scroll_into_view_if_needed()
        p.wait_for_function("() => document.querySelector('#program .prog-live')?.naturalWidth===1280")
        p.wait_for_timeout(400)
        self.assertGreater(self.frame_requests,count,'missing frames after returning')
        self.assertFalse(self.writes, self.writes)
