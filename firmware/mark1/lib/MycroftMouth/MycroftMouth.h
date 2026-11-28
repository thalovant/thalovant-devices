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
#pragma once

#include <Arduino.h>
#include "MycroftHT1632.h"

class MycroftMouth {
public:
	static MycroftMouth& instance() { return *m_instance; }

	enum State {
		NONE, TALK, LISTEN, THINK, TEXT, VISEME, ICON
	};

	MycroftMouth(int pinCS1, int pinWR, int pinDATA, int plates);
	template <size_t y>
	void drawImage(int8_t pos, int8_t index, const char(&imgs)[y][16]) {
		readBuffer(index, imgs);
		setPanel(pos, buffer);
	}
	void setPanel(int8_t pos, const char (&IMG)[16]);
	void render();
	void staticText(const String& text, int8_t pos, int8_t fontIndex);
	void reset();
	void update();
	void talk();
	void fakeTalk();	// for TTS with no Viseme support
	void think();
	void listen();
	void viseme(const String& str);
	void showIcon(const char *strIcon);
	// Takes over the String's buffer when the text is long: there is no memory for a second copy of it.
	void write(String &value);
	void setLevel(long level);	// the LEDs' brightness, 1 to 16 (16 is how it starts)
	void setSpeed(long ms);		// how long a scrolling text takes to move one LED (150 at start)
	// Lips `width` LEDs wide (2 to 32) and `height` rows open (0, closed, to 6), in the middle. Like a viseme,
	// not drawn over a text or a picture.
	void lips(long width, long height);
	State getState() const { return state; }

	MycroftHT1632 ht1632;

private:
        static MycroftMouth* 	m_instance;
	State			state;
	byte 			i, total;
	String 			textBuf;
	char 			buffer[16];
	int 			textWd, textIdx, plates;
	uint16_t		textStep = 150;
	unsigned long 		nextTime;
	State 			lastState;

	void updateText();
	void dropLongText();
	void drawJoinedIcon(const char *first, const char *rest) __attribute__((noinline));
	void drawIcon(const char *icon);
	void resetCounters(State state);
	void drawFrame(byte i, State anim);
	template <size_t x>
	void readBuffer(byte idx, const char(&anim)[x][16]) {
		byte size = sizeof(buffer);
		for (byte j = 0; j < size; j++) {
			buffer[j] = (char) pgm_read_byte(&(anim[idx][j]));
		}
	}
	void readBufferState(byte idx, State anim);
};
