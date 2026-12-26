/*
 * GLES3/gl3.h -- the names of OpenGL ES 3.0 that sdv/cluster/scene uses, for the fuzz target fz_street alone (sdv/fuzz).
 * The functions are fz_street.cpp's: they draw nothing and check what each call reads. No program is built with this.
 */
#ifndef SDV_FUZZ_GL3_H
#define SDV_FUZZ_GL3_H

#include <stddef.h>
#include <stdint.h>

typedef unsigned int GLenum, GLuint, GLbitfield;
typedef int GLint, GLsizei;
typedef float GLfloat;
typedef char GLchar;
typedef unsigned char GLboolean, GLubyte;
typedef ptrdiff_t GLsizeiptr, GLintptr;

#define GL_ARRAY_BUFFER 0x8892
#define GL_BLEND 0xBE2
#define GL_BYTE 0x1400
#define GL_CLAMP_TO_EDGE 0x812F
#define GL_COLOR_ATTACHMENT0 0x8CE0
#define GL_COLOR_BUFFER_BIT 0x4000
#define GL_COMPILE_STATUS 0x8B81
#define GL_CULL_FACE 0xB44
#define GL_DEPTH_BUFFER_BIT 0x100
#define GL_DEPTH_TEST 0xB71
#define GL_DYNAMIC_DRAW 0x88E8
#define GL_ELEMENT_ARRAY_BUFFER 0x8893
#define GL_FALSE 0x0
#define GL_FLOAT 0x1406
#define GL_FRAGMENT_SHADER 0x8B30
#define GL_FRAMEBUFFER 0x8D40
#define GL_FRAMEBUFFER_BINDING 0x8CA6
#define GL_FRAMEBUFFER_COMPLETE 0x8CD5
#define GL_INVALID_INDEX 0xFFFFFFFFu
#define GL_LEQUAL 0x203
#define GL_LINEAR 0x2601
#define GL_LINEAR_MIPMAP_LINEAR 0x2703
#define GL_LINK_STATUS 0x8B82
#define GL_NO_ERROR 0x0
#define GL_ONE 0x1
#define GL_ONE_MINUS_SRC_ALPHA 0x303
#define GL_R8 0x8229
#define GL_RED 0x1903
#define GL_RENDERER 0x1F01
#define GL_RGB10_A2 0x8059
#define GL_RGBA 0x1908
#define GL_RGBA8 0x8058
#define GL_SCISSOR_TEST 0xC11
#define GL_STATIC_DRAW 0x88E4
#define GL_STENCIL_TEST 0xB90
#define GL_TEXTURE0 0x84C0
#define GL_TEXTURE1 0x84C1
#define GL_TEXTURE_2D 0xDE1
#define GL_TEXTURE_2D_ARRAY 0x8C1A
#define GL_TEXTURE_MAG_FILTER 0x2800
#define GL_TEXTURE_MIN_FILTER 0x2801
#define GL_TEXTURE_WRAP_S 0x2802
#define GL_TEXTURE_WRAP_T 0x2803
#define GL_TRIANGLES 0x4
#define GL_TRIANGLE_STRIP 0x5
#define GL_TRUE 0x1
#define GL_UNIFORM_BUFFER 0x8A11
#define GL_UNPACK_ALIGNMENT 0xCF5
#define GL_UNSIGNED_BYTE 0x1401
#define GL_UNSIGNED_INT 0x1405
#define GL_UNSIGNED_SHORT 0x1403
#define GL_VERTEX_SHADER 0x8B31
#define GL_VIEWPORT 0xBA2

#ifdef __cplusplus
extern "C" {
#endif

/* Read or answered by the target. */
GLenum glGetError(void);
void glGenBuffers(GLsizei n, GLuint *out);
void glDeleteBuffers(GLsizei n, const GLuint *of);
void glBindBuffer(GLenum target, GLuint b);
void glBindBufferBase(GLenum target, GLuint index, GLuint b);
void glBufferData(GLenum target, GLsizeiptr n, const void *data, GLenum use);
void glBufferSubData(GLenum target, GLintptr at, GLsizeiptr n, const void *data);
void glGenVertexArrays(GLsizei n, GLuint *out);
void glDeleteVertexArrays(GLsizei n, const GLuint *of);
void glBindVertexArray(GLuint a);
void glEnableVertexAttribArray(GLuint i);
void glVertexAttribPointer(GLuint i, GLint n, GLenum type, GLboolean normal, GLsizei stride, const void *offset);
void glVertexAttribDivisor(GLuint i, GLuint d);
void glDrawArrays(GLenum mode, GLint first, GLsizei n);
void glDrawElements(GLenum mode, GLsizei n, GLenum type, const void *offset);
void glDrawElementsInstanced(GLenum mode, GLsizei n, GLenum type, const void *offset, GLsizei instances);
void glTexImage2D(GLenum t, GLint level, GLint inner, GLsizei w, GLsizei h, GLint border, GLenum form, GLenum type, const void *data);
void glTexSubImage2D(GLenum t, GLint level, GLint x, GLint y, GLsizei w, GLsizei h, GLenum form, GLenum type, const void *data);
void glUniform3fv(GLint at, GLsizei n, const GLfloat *v);
void glUniform4fv(GLint at, GLsizei n, const GLfloat *v);
void glGetIntegerv(GLenum what, GLint *out);
void glGetShaderiv(GLuint s, GLenum what, GLint *out);
void glGetProgramiv(GLuint p, GLenum what, GLint *out);
void glGenTextures(GLsizei n, GLuint *out);
void glGenFramebuffers(GLsizei n, GLuint *out);
GLenum glCheckFramebufferStatus(GLenum t);
const GLubyte *glGetString(GLenum what);
GLuint glCreateProgram(void);
GLuint glCreateShader(GLenum type);
GLuint glGetUniformBlockIndex(GLuint p, const GLchar *name);
GLint glGetUniformLocation(GLuint p, const GLchar *name);

#ifdef __cplusplus
}
#endif

/* Without an effect here. */
static inline void glActiveTexture(GLenum) {}
static inline void glAttachShader(GLuint, GLuint) {}
static inline void glBindFramebuffer(GLenum, GLuint) {}
static inline void glBindTexture(GLenum, GLuint) {}
static inline void glBlendFunc(GLenum, GLenum) {}
static inline void glClear(GLbitfield) {}
static inline void glClearColor(GLfloat, GLfloat, GLfloat, GLfloat) {}
static inline void glClearDepthf(GLfloat) {}
static inline void glColorMask(GLboolean, GLboolean, GLboolean, GLboolean) {}
static inline void glCompileShader(GLuint) {}
static inline void glDeleteFramebuffers(GLsizei, const GLuint *) {}
static inline void glDeleteProgram(GLuint) {}
static inline void glDeleteShader(GLuint) {}
static inline void glDeleteTextures(GLsizei, const GLuint *) {}
static inline void glDepthFunc(GLenum) {}
static inline void glDepthMask(GLboolean) {}
static inline void glDisable(GLenum) {}
static inline void glEnable(GLenum) {}
static inline void glFramebufferTextureLayer(GLenum, GLenum, GLuint, GLint, GLint) {}
static inline void glGenerateMipmap(GLenum) {}
static inline void glGetProgramInfoLog(GLuint, GLsizei, GLsizei *, GLchar *) {}
static inline void glGetShaderInfoLog(GLuint, GLsizei, GLsizei *, GLchar *) {}
static inline void glLinkProgram(GLuint) {}
static inline void glPixelStorei(GLenum, GLint) {}
static inline void glShaderSource(GLuint, GLsizei, const GLchar *const *, const GLint *) {}
static inline void glTexParameteri(GLenum, GLenum, GLint) {}
static inline void glTexStorage2D(GLenum, GLsizei, GLenum, GLsizei, GLsizei) {}
static inline void glTexStorage3D(GLenum, GLsizei, GLenum, GLsizei, GLsizei, GLsizei) {}
static inline void glUniform1i(GLint, GLint) {}
static inline void glUniformBlockBinding(GLuint, GLuint, GLuint) {}
static inline void glUseProgram(GLuint) {}
static inline void glViewport(GLint, GLint, GLsizei, GLsizei) {}

#endif
