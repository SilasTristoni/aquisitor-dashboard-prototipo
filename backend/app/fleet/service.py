"""Windows Service Control Manager entry point, packaged with pywin32."""

import threading

import servicemanager
import win32service
import win32serviceutil

from app.fleet.agent import execute


def dispatch(path):
    class AcquisitionAgent(win32serviceutil.ServiceFramework):
        _svc_name_ = "ThermoPowerAgent"
        _svc_display_name_ = "ThermoPower Agent"

        def __init__(self, args):
            super().__init__(args)
            self.stop_requested = threading.Event()

        def SvcStop(self):
            self.ReportServiceStatus(win32service.SERVICE_STOP_PENDING, waitHint=30000)
            self.stop_requested.set()

        def SvcDoRun(self):
            execute(path, self.stop_requested.is_set)

    servicemanager.Initialize()
    servicemanager.PrepareToHostSingle(AcquisitionAgent)
    servicemanager.StartServiceCtrlDispatcher()
