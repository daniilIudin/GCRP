import requests

from gcrp.public_download import download_public


def test_reference_stream_resumes_after_connection_break_with_validator(tmp_path,monkeypatch):
    class Response:
        url='https://archive.stsci.edu/reference'
        def __init__(self,second):
            self.status_code=206 if second else 200
            self.headers={'ETag':'"published-version"','Content-Length':'3' if second else '6'}
            if second:self.headers['Content-Range']='bytes 3-5/6'
            self.second=second
        def raise_for_status(self):pass
        def iter_content(self,size):
            yield b'def' if self.second else b'abc'
            if not self.second:raise requests.ConnectionError('transfer interrupted')
    class Session:
        calls=[]
        def get(self,url,**kwargs):
            self.calls.append(kwargs['headers']);return Response(len(self.calls)==2)
    session=Session();monkeypatch.setattr('gcrp.public_download.time.sleep',lambda _:None)
    path=download_public('https://archive.stsci.edu/reference',tmp_path/'catalogue.txt',session=session)
    assert path.read_bytes()==b'abcdef'
    assert session.calls[1]=={'Range':'bytes=3-','If-Range':'"published-version"'}
