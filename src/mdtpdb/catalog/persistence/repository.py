# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

from abc import ABC, abstractmethod
from ..metadata.model import Metadata

class MetadataRepository(ABC):

    @abstractmethod
    def save(self, metadata: Metadata):
        pass

    @abstractmethod
    def load(self):
        pass
