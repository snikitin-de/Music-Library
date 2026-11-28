import asyncio
import contextlib
import io
import json
import sys
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
import shazam_recognize as helper
import report_server
from audio_identity import public_result
from types import SimpleNamespace


class ShazamHelperTests(unittest.TestCase):
    def test_process_diagnostics_are_not_exposed_as_the_user_error(self):
        process=SimpleNamespace(returncode=1,stdout=json.dumps({'ok':False,'error':'Отсутствует mutagen.'}),stderr='Traceback (most recent call last):\n private path')
        with contextlib.redirect_stdout(io.StringIO()),self.assertRaisesRegex(RuntimeError,'Отсутствует mutagen'):
            report_server.shazam_response(process)
        sig={'size':1}
        evidence={'version':2,'signature':sig,'status':'uncertain','segments':[{'offset':0,'error':"Traceback (most recent call last):\nModuleNotFoundError: No module named 'mutagen'"}]}
        row=public_result({'path':'file.wav','file_signature':sig,'identity':evidence})
        self.assertIn('mutagen',row['segments'][0]['error'])
        self.assertIn('Предыдущая проверка',row['segments'][0]['error'])
        self.assertNotIn('В окружении Shazam отсутствует',row['segments'][0]['error'])
        self.assertNotIn('Traceback',json.dumps(row))
        self.assertIn('Traceback',evidence['segments'][0]['error'])

    def test_segment_mode_uses_duration_and_handles_each_fragment_without_a_traceback(self):
        with tempfile.TemporaryDirectory() as temp:
            source=Path(temp)/'sample.wav'
            with wave.open(str(source),'wb') as audio:
                audio.setnchannels(1);audio.setsampwidth(2);audio.setframerate(8000);audio.writeframes(b'\0\0'*8000*30)
            calls=[]
            async def recognize(path,start,length):
                calls.append((path,start,length))
                raise TimeoutError('private traceback details')
            with patch.object(helper,'recognize',recognize):
                result=asyncio.run(helper.recognize_segments(source))
            self.assertEqual([start for _,start,_ in calls],[4.5,13.5,18.0])
            self.assertTrue(all(length==12 for _,_,length in calls))
            self.assertEqual([s['error'] for s in result['segments']],['Shazam не ответил вовремя.']*3)

    def test_missing_dependency_is_reported_as_structured_segment_error(self):
        with tempfile.TemporaryDirectory() as temp:
            source=Path(temp)/'sample.wav';source.write_bytes(b'audio')
            async def broken(path):
                raise ModuleNotFoundError("No module named 'mutagen'",name='mutagen')
            output=io.StringIO()
            with patch.object(sys,'argv',['helper','--file',str(source),'--segments']), patch.object(helper,'recognize_segments',broken), contextlib.redirect_stdout(output):
                status=helper.main()
            self.assertEqual(status,0)
            result=json.loads(output.getvalue())
            self.assertFalse(result['ok'])
            self.assertIn('mutagen',result['segments'][0]['error'])
            self.assertNotIn('Traceback',output.getvalue())
