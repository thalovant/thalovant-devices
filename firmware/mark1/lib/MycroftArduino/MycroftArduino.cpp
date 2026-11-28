// Modified by Thalovant, 2026. The changes are listed in firmware/mark1/README.md.
/**                                                                         
#Copyright 2017, Mycroft AI, Inc.
#
#Licensed under the Apache License, Version 2.0 (the "License");
#you may not use this file except in compliance with the License.
#You may obtain a copy of the License at
#
#    http://www.apache.org/licenses/LICENSE-2.0
#
#Unless required by applicable law or agreed to in writing, software
#distributed under the License is distributed on an "AS IS" BASIS,
#WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
#See the License for the specific language governing permissions and
#limitations under the License.
**/
#include <Arduino.h>
#include <avr/wdt.h>
#include "MycroftArduino.h"

MycroftArduino::MycroftArduino(uint8_t speakerPin) : speakerPin(speakerPin) { }

void MycroftArduino::setup() {
	pinMode(LED_BUILTIN, OUTPUT);
	pinMode(this->speakerPin, OUTPUT);
	digitalWrite(LED_BUILTIN, LOW);
	digitalWrite(this->speakerPin, HIGH);
}

void MycroftArduino::reset() {
	blink(1, 1000);
	// A real reset of the whole chip, by letting the watchdog bite; a jump to 0 left the hardware as it was.
	wdt_enable(WDTO_15MS);
	wdt_reset();		// count the new, short period from now
	for (;;) { }
}

void MycroftArduino::mute() {
	digitalWrite(this->speakerPin, LOW);
}

void MycroftArduino::unmute() {
	digitalWrite(this->speakerPin, HIGH);
}

void MycroftArduino::blink(long times, unsigned long wait) {
	for (long i = 0; i < times && i < 10; ++i) {
		wdt_reset();
		digitalWrite(LED_BUILTIN, HIGH);
		delay(wait);
		digitalWrite(LED_BUILTIN, LOW);
		delay(wait);
	}
}
